"""Unsafe Rust as suppressions (docs/rules.md section 7, #661): each `unsafe` block, fn, impl, trait and extern block
switches off the compiler's safety checks, so it needs a reason, a `// SAFETY:` comment on its line, the lines above
or inside the block (for a fn or trait, a doc comment's `# Safety` section too).

A hand-written lexer blanks comments and string literals (raw strings too), so `unsafe` in them, raw identifiers
(`r#unsafe`) and fn pointer types (`unsafe fn()`) are not uses.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from project_validator.ecosystems.rust import RUST_LANGUAGE, cargo_argv
from project_validator.ecosystems.rust.lints import package_reach
from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.paths import directory_of
from project_validator.facts.practices import command_text
from project_validator.facts.suppressions import KEY, Marker, Suppression
from project_validator.facts.tools import ToolRun, owner


@dataclass(frozen=True, slots=True)
class _Comment:
    start: int  # offset in the text
    end: int
    text: str  # without its markers


@dataclass(frozen=True, slots=True)
class _Lexed:
    """The text with comments and literal contents blanked (lines kept), and its comments."""

    code: str
    comments: tuple[_Comment, ...]


_COMMENT_MARKERS = re.compile(r"^(?://[/!]?|/\*[*!]?)|\*/$")


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _block_end(text: str, start: int) -> int:
    """The end of the (nestable) block comment starting at `start`."""
    depth, at = 0, start
    while at < len(text):
        if text.startswith("/*", at):
            depth, at = depth + 1, at + 2
        elif text.startswith("*/", at):
            depth, at = depth - 1, at + 2
            if not depth:
                return at
        else:
            at += 1
    return len(text)


def _string_end(text: str, start: int) -> int:
    """The end of the string literal whose opening quote is at `start`."""
    at = start + 1
    while at < len(text) and text[at] != '"':
        at += 2 if text[at] == "\\" else 1
    return min(at + 1, len(text))


def _char_end(text: str, start: int) -> int:
    """The end of the char literal at `start`, or `start + 1` for a lifetime's quote (`'a`)."""
    if text.startswith("\\", start + 1):
        close = text.find("'", start + 3)
        return len(text) if close < 0 else close + 1
    return start + 3 if text.startswith("'", start + 2) else start + 1


def _literal_end(text: str, found: re.Match[str]) -> int:
    """The end of the comment or literal `_START` `found`."""
    at = found.start()
    if text.startswith("//", at):
        end = text.find("\n", at)
        return len(text) if end < 0 else end
    if text.startswith("/*", at):
        return _block_end(text, at)
    if text[at] == '"':
        return _string_end(text, at)
    if text[at] == "'":
        return _char_end(text, at)
    hashes = found["hashes"]
    close = text.find('"' + hashes, found.end())
    return len(text) if close < 0 else close + 1 + len(hashes)


# Where a comment or literal may start: a raw string's prefix only outside an identifier (not `r#ident`).
_START = re.compile(r"""//|/\*|"|'|(?<!\w)[bc]?r(?P<hashes>#*)\"""")


def _lexed(text: str) -> _Lexed:
    parts: list[str] = []
    comments: list[_Comment] = []
    done = 0
    found = _START.search(text)
    while found:
        at, end = found.start(), _literal_end(text, found)
        if end > at + 1:  # not a lifetime's quote
            parts.append(text[done:at])
            if text.startswith(("//", "/*"), at):
                comments.append(_Comment(at, end, _COMMENT_MARKERS.sub("", text[at:end]).strip()))
            parts.append(_blank(text[at:end]))
            done = end
        found = _START.search(text, max(end, at + 1))
    parts.append(text[done:])
    return _Lexed("".join(parts), tuple(comments))


# Literals are blanked whole, so an ABI string (`extern "C"`) is only spaces.
_USE = re.compile(
    r"(?<![\w#])unsafe\s*(?:(?P<block>\{)|(?P<fn>(?<=\s)(?:extern\s+)?fn\s+\w)|(?P<impl>(?<=\s)impl\b)"
    r"|(?P<trait>(?<=\s)(?:auto\s+)?trait\b)|(?P<extern>(?<=\s)extern\s*\{))"
)
_KINDS = {"block": "block", "fn": "fn", "impl": "impl", "trait": "trait", "extern": "extern block"}
_SAFETY = re.compile(r"\bsafety:", re.IGNORECASE)
# A doc comment's `# Safety` section, the convention for an unsafe fn or trait (clippy::missing_safety_doc).
_SAFETY_SECTION = re.compile(r"^#+\s*safety\b", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"^\s*#!?\[.*\]\s*$")
_REASON = re.compile(r"\w{2,}|https?://")


@dataclass(frozen=True, slots=True)
class _Source:
    """Lexed source with its line starts and its comments by the line they start on (0-based)."""

    lexed: _Lexed
    starts: list[int]
    comments: dict[int, list[_Comment]]

    @classmethod
    def of(cls, text: str) -> _Source:
        lexed = _lexed(text)
        starts = [0, *(found.end() for found in re.finditer("\n", text))]
        comments: dict[int, list[_Comment]] = {}
        for comment in lexed.comments:
            comments.setdefault(bisect_right(starts, comment.start) - 1, []).append(comment)
        return cls(lexed, starts, comments)

    def line(self, number: int) -> str:
        end = self.starts[number + 1] if number + 1 < len(self.starts) else len(self.lexed.code)
        return self.lexed.code[self.starts[number] : end]

    def above(self, number: int) -> list[_Comment]:
        """The comments on the lines just above line `number`, skipping attributes, in order."""
        found: list[_Comment] = []
        while number > 0:
            number -= 1
            code, here = self.line(number), self.comments.get(number, [])
            if _ATTRIBUTE.match(code):
                continue
            if code.strip() or not here:
                break
            found = here + found
        return found

    def _ends_line(self, at: int) -> bool:
        end = self.lexed.code.find("\n", at)
        return not self.lexed.code[at + 1 : None if end < 0 else end].strip()

    def statement_line(self, at: int) -> int:
        """The line the statement holding offset `at` starts on: clippy's undocumented_unsafe_blocks walks up through
        enclosing expressions (calls, method chains, `let`) to it. Scanning back, a `;`, an unclosed `{`, a `}` ending
        its line, or a `,` outside parentheses (a match arm, a field) ends the walk."""
        code, depth, comma, start = self.lexed.code, 0, -1, -1
        for back in range(at - 1, -1, -1):
            char = code[back]
            if char in ")]" or (char == "}" and (depth or not self._ends_line(back))):
                depth += 1
            elif char in "([{" and depth:
                depth -= 1
            elif depth:
                continue
            elif char in "([":
                comma = -1  # inside arguments: the call is the enclosing expression
            elif char in ";{}":
                start = back
                break
            elif char == "," and comma < 0:
                comma = back
        start = max(start, comma)
        offset = len(code) - len(code[start + 1 :].lstrip())
        return bisect_right(self.starts, offset) - 1

    def inside(self, brace: int) -> list[_Comment]:
        """The comments inside the braces opening at `brace`."""
        code, depth = self.lexed.code, 0
        close = len(code)
        for at in range(brace, len(code)):
            depth += {"{": 1, "}": -1}.get(code[at], 0)
            if not depth:
                close = at
                break
        return [comment for comment in self.lexed.comments if brace < comment.start < close]


def _reason(comments: list[_Comment], *, section: bool) -> str | None:
    """The reason `comments` give: the text after `SAFETY:` (or a `# Safety` heading); None if they have neither."""
    lines = [line.strip().lstrip("*").strip() for comment in comments for line in comment.text.splitlines()]
    for number, line in enumerate(lines):
        if found := _SAFETY.search(line):
            return " ".join([line[found.end() :], *lines[number + 1 :]]).strip()
        if section and _SAFETY_SECTION.match(line):
            return " ".join(lines[number + 1 :]).strip()
    return None


def _use(source: _Source, found: re.Match[str]) -> Suppression:
    kind = _KINDS[found.lastgroup or "block"]
    line = bisect_right(source.starts, found.start()) - 1
    statement = source.statement_line(found.start())
    near = source.above(line) + source.comments.get(line, [])
    if statement < line:
        near = source.above(statement) + near
    if kind in ("block", "extern block"):
        near += source.inside(found.end() - 1)
    near = list(dict.fromkeys(near))  # the statement's comments may be the line's
    reason = " ".join((_reason(near, section=kind in ("fn", "trait")) or "").split())
    reason = reason if _REASON.search(reason) else ""
    return Suppression(
        rules=(f"unsafe {kind}",),
        justified=bool(reason),
        kind=KEY,
        line=line + 1,
        reason=reason,
        what=f"an unsafe {kind}",
    )


def unsafe_uses(text: str) -> Iterator[Suppression]:
    """Each `unsafe` use in Rust source `text`, with its reason."""
    if "unsafe" not in text:
        return
    source = _Source.of(text)
    for found in _USE.finditer(source.lexed.code):
        yield _use(source, found)


_LINT = "undocumented_unsafe_blocks"
_DENIED = frozenset({"deny", "forbid"})
_DENY_FLAG = re.compile(rf"""(?:-[DF]|--deny|--forbid)[=\s"',]*clippy::{_LINT}\b""")
_WARN_FLAG = re.compile(rf"""(?:-W|--warn)[=\s"',]*clippy::{_LINT}\b""")
_DENY_WARNINGS = re.compile(r"""(?:-D|--deny)[=\s"',]*warnings\b""")


def _level(setting: Setting) -> str:
    return str(setting.value) if setting.key in (_LINT, f"{_LINT}.level") else ""


def _clippy_lines(run: ToolRun, facts: Facts) -> Iterator[str]:
    """The CI commands behind a clippy run, as run (with their environment)."""
    for command in facts.of(Command):
        if (command.origin, command.job) == (run.origin, run.job):
            argv = cargo_argv(resolved(command))
            if starts_with(argv, ("cargo", "clippy"), ("cargo-clippy",)):
                yield command_text(command)


def _levels(facts: Facts, path: str) -> set[str]:
    """The levels clippy's settings give `undocumented_unsafe_blocks` in `path`'s package: its manifest's `[lints]`
    (inherited `[workspace.lints]` too) and its crate roots' attributes (docs/rules.md section 4, #900)."""
    package = package_reach(path, facts).targets
    return {
        _level(setting) for setting in facts.settings("clippy") if package_reach(setting.path, facts).targets & package
    }


def _reaching(run: ToolRun, path: str, facts: Facts) -> bool:
    """Whether a clippy run reaches `path`: it covers the unit holding it (`cd a && cargo clippy` covers a only; one
    in `a/src` covers a). A clippy run names no paths, so the unit decides."""
    from project_validator.facts.structure import Unit  # structure imports the ecosystems, which import this

    units = tuple(unit.directory for unit in facts.of(Unit))
    return run.covers(owner(directory_of(path), units), units)


def reasons_enforced(facts: Facts, path: str) -> bool:
    """Whether a clippy run before merge on `path` denies `undocumented_unsafe_blocks` there: by its level in the
    package's settings or the run's flags, or warned with warnings denied. It then fails a change whose `unsafe` gives
    no reason (docs/rules.md section 7)."""
    levels = _levels(facts, path)
    runs = (
        run for run in facts.of(ToolRun) if run.tool == "clippy" and not run.advisory and _reaching(run, path, facts)
    )
    for line in (line for run in runs for line in _clippy_lines(run, facts)):
        if levels & _DENIED or _DENY_FLAG.search(line):
            return True
        if ("warn" in levels or _WARN_FLAG.search(line)) and _DENY_WARNINGS.search(line):
            return True
    return False


UNSAFE_RUST = Marker(tool="rustc", languages=RUST_LANGUAGE, find=unsafe_uses, enforced=reasons_enforced)


__all__ = ["UNSAFE_RUST", "reasons_enforced", "unsafe_uses"]
