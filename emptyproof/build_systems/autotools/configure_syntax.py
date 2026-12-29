"""The syntax of `configure.ac`: m4 macro calls (`AS_IF([test ...], [...])`) and the shell code between them, with
positions, without running m4 or the shell.

A macro call is a name followed by `(`, or a bare name of autoconf's families (`AC_`, `PKG_`, ...) or of a macro the
file defines. Arguments are kept as file ranges without leading white space and one level of `[quotes]`, so their
code is read in turn, as m4 rescans it. Top-level quoted text is shell code; `dnl` and `#` comments are dropped. Shell
code splits into statements at line ends and `;` outside quotes.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

from emptyproof.parsing import IDENTIFIER, Problem, Span

# Autoconf's macro families, which are calls even without parentheses (`AC_PROG_CC`).
_FAMILY = re.compile(r"(?:A[CMSXU]|LT|PKG|gl|m4|_A[CM])_\w+")


@dataclass(frozen=True, slots=True)
class Source:
    """A file's text, and where each of its lines starts."""

    text: str
    starts: tuple[int, ...]

    @staticmethod
    def of(text: str) -> Source:
        return Source(text, (0, *(match.end() for match in re.finditer("\n", text))))

    def span(self, start: int, end: int) -> Span:
        line = bisect.bisect_right(self.starts, start)
        end_line = bisect.bisect_right(self.starts, max(start, end - 1))
        return Span(line, start - self.starts[line - 1] + 1, end_line, end - self.starts[end_line - 1] + 1)


@dataclass(frozen=True, slots=True)
class Macro:
    """A macro call: its name, and the range of the file each argument is written in."""

    name: str
    arguments: tuple[tuple[int, int], ...]
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Statement:
    """A shell statement between macro calls, as written, and where it is."""

    text: str
    start: int
    end: int


type Node = Macro | Statement


@dataclass(slots=True)
class Parsed:
    nodes: list[Node]
    problems: list[Problem]


def parse(source: Source, start: int, end: int, defined: frozenset[str] = frozenset()) -> Parsed:
    """The macro calls and shell statements from `start` to `end`; `defined` names the file's own macros."""
    return _Reader(source, end, defined).read(start)


class _Reader:
    def __init__(self, source: Source, end: int, defined: frozenset[str]) -> None:
        self.source, self.text, self.end, self.defined = source, source.text, end, defined
        self.parsed = Parsed([], [])
        self.shell: list[tuple[int, int]] = []

    def read(self, position: int) -> Parsed:
        """Each piece of the text in turn: a comment, a quoted string, a macro call, or shell code."""
        piece = position
        while position < self.end:
            if skip := self._comment(position):
                self.shell.append((piece, position))
                piece = position = skip
                continue
            if skip := self._quoted(position):
                position = skip
                continue
            if (match := IDENTIFIER.match(self.text, position, self.end)) and self._starts_word(position):
                called = self._macro(match)
                if called is not None:
                    self.shell.append((piece, position))
                    self._statements()
                    self.parsed.nodes.append(called)
                    piece = position = called.end
                    continue
                position = match.end()
                continue
            position += 1
        self.shell.append((piece, self.end))
        self._statements()
        return self.parsed

    def _starts_word(self, position: int) -> bool:
        return position == 0 or not (self.text[position - 1].isalnum() or self.text[position - 1] in "_$")

    def _comment(self, position: int) -> int | None:
        """Past a `dnl` or `#` comment (with its line end, for `dnl`), if one starts here."""
        text = self.text
        if text.startswith("dnl", position) and self._starts_word(position) and not _word_char(text, position + 3):
            line_end = text.find("\n", position, self.end)
            return self.end if line_end < 0 else line_end + 1
        if text[position] == "#" and (position == 0 or text[position - 1] in " \t\n;"):
            line_end = text.find("\n", position, self.end)
            return self.end if line_end < 0 else line_end
        return None

    def _quoted(self, position: int) -> int | None:
        """Past quoted text at the top level (`[...]`, nested): shell code, never a macro call."""
        if self.text[position] != "[":
            return None
        depth = 0
        for index in range(position, self.end):
            depth += {"[": 1, "]": -1}.get(self.text[index], 0)
            if depth == 0:
                return index + 1
        self.parsed.problems.append(Problem("a [quote] is never closed", self.source.span(position, position + 1)))
        return self.end

    def _macro(self, match: re.Match[str]) -> Macro | None:
        """The macro call `match` names; None when it is no call."""
        name, after = match[0], match.end()
        if after < self.end and self.text[after] == "(":
            arguments, closing = _arguments(self.source, after + 1, self.end, self.parsed.problems)
            return Macro(name, arguments, match.start(), closing)
        assigned = self.text.startswith("=", after) or self.text.startswith("+=", after)
        if not assigned and (_FAMILY.fullmatch(name) or name in self.defined):
            return Macro(name, (), match.start(), after)
        return None

    def _statements(self) -> None:
        """The shell statements of the code gathered since the last macro call."""
        for start, end in self.shell:
            self.parsed.nodes += statements(self.text, start, end)
        self.shell = []


def _word_char(text: str, position: int) -> bool:
    return position < len(text) and (text[position].isalnum() or text[position] == "_")


def _arguments(
    source: Source, position: int, end: int, problems: list[Problem]
) -> tuple[tuple[tuple[int, int], ...], int]:
    """The ranges of the arguments of a call whose `(` is just before `position`, and the end of the call."""
    text, found = source.text, []
    depth = quoted = 0
    start = position
    for index in range(position, end):
        character = text[index]
        if quoted:
            quoted += {"[": 1, "]": -1}.get(character, 0)
        elif character == "[":
            quoted = 1
        elif character == "(":
            depth += 1
        elif character == ")" and depth:
            depth -= 1
        elif character in ",)" and not depth:
            found.append(_unquoted(text, start, index))
            if character == ")":
                return tuple(found), index + 1
            start = index + 1
    problems.append(Problem("a macro call is never closed", source.span(position - 1, position)))
    found.append(_unquoted(text, start, end))
    return tuple(found), end


def _unquoted(text: str, start: int, end: int) -> tuple[int, int]:
    """An argument's range without the white space around it and one level of quotes."""
    while start < end and text[start] in " \t\n":
        start += 1
    while end > start and text[end - 1] in " \t\n":
        end -= 1
    if end - start >= 2 and text[start] == "[" and text[end - 1] == "]":
        return start + 1, end - 1
    return start, end


# What ends a statement outside quotes: a line end, `;`, or the `;;` that ends a case branch.
_ENDS = re.compile(r";;|[;\n]")


def statements(text: str, start: int, end: int) -> list[Statement]:
    """The shell statements from `start` to `end`; a `\\`-continued line is one statement. m4 quotes are dropped."""
    found: list[Statement] = []
    piece, position, quote = start, start, ""
    while position < end:
        character = text[position]
        if quote:
            quote = "" if character == quote and text[position - 1] != "\\" else quote
        elif character in "\"'":
            quote = character
        elif character == "\\" and text.startswith("\n", position + 1):
            position += 2
            continue
        elif match := _ENDS.match(text, position, end):
            found += _statement(text, piece, position, match[0])
            piece = position = match.end()
            continue
        position += 1
    return found + _statement(text, piece, end, "")


def _statement(text: str, start: int, end: int, ending: str) -> list[Statement]:
    written = text[start:end].replace("\\\n", " ").replace("[", "").replace("]", "").strip()
    found = [Statement(written, start, end)] if written else []
    return [*found, Statement(";;", end, end + 2)] if ending == ";;" else found


__all__ = ["Macro", "Node", "Parsed", "Source", "Statement", "parse", "statements"]
