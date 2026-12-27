"""Text-search helpers used by the checks and by heuristic CI parsing."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from project_validator.parsing import ParseError


@dataclass(frozen=True, slots=True)
class Pattern:
    name: str
    regex: re.Pattern[str]


def pattern(name: str, regex: str) -> Pattern:
    return Pattern(name, re.compile(regex, re.IGNORECASE))


def line_pattern(name: str, regex: str) -> Pattern:
    """A setting found in a file's text, `^` and `$` at each line (#913)."""
    return Pattern(name, re.compile(regex, re.MULTILINE))


def matching_names(texts: Iterable[str], patterns: Iterable[Pattern]) -> list[str]:
    """Names of the patterns found in any text, in pattern order and without duplicates."""
    texts = tuple(texts)
    found = (p.name for p in patterns if any(p.regex.search(text) for text in texts))
    return list(dict.fromkeys(found))


# A string, a comment, or a trailing comma before a closing bracket.
_JSONC_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|,(?=\s*[}\]])', re.DOTALL)


def _blank_unless_string(match: re.Match[str]) -> str:
    token = match[0]
    return token if token.startswith('"') else re.sub(r"[^\n]", " ", token)


def strip_json_comments(text: str) -> str:
    """JSONC as plain JSON; comments become blanks, so positions are kept."""
    return _JSONC_TOKENS.sub(_blank_unless_string, _JSONC_TOKENS.sub(_blank_unless_string, text))


class JsonSyntaxError(ParseError):
    """Text that is not one JSON value, located at the breaking token (line and column from 1)."""


_JSON_TOKEN = re.compile(
    r"""[ \t\n\r]*(?:(?P<open>[\[{])|(?P<close>[\]}])|(?P<colon>:)|(?P<comma>,)"""
    r"""|(?P<value>"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"|true|false|null"""
    r"""|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?))"""
)


# Open containers, each with what may come next: "value", "key", "colon", "comma or close" (or "value or close" and
# "key or close" right after it opens).
type _Stack = list[list[str]]


def _value(stack: _Stack, match: re.Match[str]) -> bool:
    """Read a value or opening bracket, valid where a value (or a string key) may come."""
    expecting = (stack[-1][1] if stack else "value").removesuffix(" or close")
    if expecting not in ("value", "key") or (expecting == "key" and not str(match["value"] or "").startswith('"')):
        return False
    if stack:
        stack[-1][1] = "colon" if expecting == "key" else "comma or close"
    if match["open"]:
        stack.append([match["open"], "key or close" if match["open"] == "{" else "value or close"])
    return True


def _close(stack: _Stack, match: re.Match[str]) -> bool:
    if not stack or stack[-1][1] == "value" or stack[-1][1] in ("key", "colon"):
        return False
    return stack.pop()[0] == {"]": "[", "}": "{"}[match["close"]]


def _colon(stack: _Stack, _match: re.Match[str]) -> bool:
    if not stack or stack[-1][1] != "colon":
        return False
    stack[-1][1] = "value"
    return True


def _comma(stack: _Stack, _match: re.Match[str]) -> bool:
    if not stack or stack[-1][1] != "comma or close":
        return False
    stack[-1][1] = "key" if stack[-1][0] == "{" else "value"
    return True


_READ = {"open": _value, "value": _value, "close": _close, "colon": _colon, "comma": _comma}


def check_json(text: str) -> None:
    """Raise `JsonSyntaxError` unless `text` is one JSON value; reads without recursion, so any depth works."""
    stack: _Stack = []
    position, done = 0, False
    while not done and (match := _JSON_TOKEN.match(text, position)) is not None:
        kind = match.lastgroup or ""
        position = match.start(kind)
        if not _READ[kind](stack, match):
            break
        position, done = match.end(), not stack and kind not in {"colon", "comma"}
    if done:
        rest = text[position:]
        position += len(rest) - len(rest.lstrip(" \t\n\r"))
    if not done or position < len(text):
        line = text.count("\n", 0, position) + 1
        raise JsonSyntaxError("malformed JSON", line, position - text.rfind("\n", 0, position))


_RANGE = re.compile(r"^(\d+)-(\d+)$")
_BRACES = re.compile(r"\{([^{}]*)\}")


def braces(text: str, *, ranges: bool = False) -> list[str]:
    """`text` with brace groups expanded: `{a,b}` into alternatives and, with `ranges` (tox's), `{0-3}` into a number
    range. A group with neither stays as written."""
    for match in _BRACES.finditer(text):
        if "," not in match[1] and not (ranges and _RANGE.match(match[1].strip())):
            continue
        alternatives: list[str] = []
        for part in match[1].split(","):
            found = _RANGE.match(part.strip()) if ranges else None
            alternatives += [str(n) for n in range(int(found[1]), int(found[2]) + 1)] if found else [part.strip()]
        head, tail = text[: match.start()], text[match.end() :]
        return [head + one + rest for one in alternatives for rest in braces(tail, ranges=ranges)]
    return [text]
