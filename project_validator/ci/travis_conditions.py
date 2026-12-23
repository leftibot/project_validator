"""Travis CI's `if:` conditions, evaluated for a run (#806): `type = push AND branch IN (main, release)`, `tag IS
present`, `NOT (type = cron)`. An attribute the run does not give, `env(...)` or what is not read is not known."""

from __future__ import annotations

import re
from collections.abc import Mapping

type _Truth = bool | None

_TOKEN = re.compile(r"\s*(\(|\)|,|!=|==|=~|!~|=|/(?:\\.|[^/\\])*/|\"[^\"]*\"|'[^']*'|[^\s(),=!~]+)")


class _NotRead(Exception):
    pass


def _tokens(text: str) -> list[str]:
    """The words of a condition, each following the last; what does not read raises."""
    found, at = [], 0
    for match in _TOKEN.finditer(text):
        if match.start() != at:
            raise _NotRead
        found.append(match[1])
        at = match.end()
    if text[at:].strip():
        raise _NotRead
    return found


def _and(left: _Truth, right: _Truth) -> _Truth:
    return False if False in (left, right) else None if None in (left, right) else True


def _or(left: _Truth, right: _Truth) -> _Truth:
    return True if True in (left, right) else None if None in (left, right) else False


def _not(value: _Truth) -> _Truth:
    return None if value is None else not value


_QUOTES, _REGEX_MARKS = "\"'", "/\"'"


def _unquoted(text: str, marks: str) -> str:
    """`text` without the marks (quotes; a regex's slashes) that open and close it."""
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in marks else text


class _Condition:
    """`OR` binds looser than `AND`, `AND` than `NOT`; keywords in any case."""

    def __init__(self, text: str, run: Mapping[str, str]) -> None:
        self.tokens = _tokens(text)
        self.run = run
        self.at = 0

    def peek(self, *words: str) -> bool:
        return self.at < len(self.tokens) and self.tokens[self.at].upper() in words

    def take(self, *words: str) -> bool:
        found = self.peek(*words)
        self.at += found
        return found

    def word(self) -> str:
        if self.at >= len(self.tokens) or self.tokens[self.at] in ("(", ")", ","):
            raise _NotRead
        self.at += 1
        return self.tokens[self.at - 1]

    def evaluate(self) -> _Truth:
        value = self.either()
        if self.at != len(self.tokens):
            raise _NotRead
        return value

    def either(self) -> _Truth:
        value = self.both()
        while self.take("OR"):
            value = _or(value, self.both())
        return value

    def both(self) -> _Truth:
        value = self.negated()
        while self.take("AND"):
            value = _and(value, self.negated())
        return value

    def negated(self) -> _Truth:
        if self.take("NOT"):
            return _not(self.negated())
        if self.take("("):
            value = self.either()
            if not self.take(")"):
                raise _NotRead
            return value
        return self.comparison()

    def attribute(self) -> str | None:
        name = self.word().lower()
        if self.take("("):  # env(NAME), a function of the run's settings
            self.word()
            if not self.take(")"):
                raise _NotRead
            return None
        return self.run.get(name)

    def comparison(self) -> _Truth:
        value = self.attribute()
        if self.take("IS"):
            negated = self.take("NOT")
            kind = self.word().lower()
            present = None if value is None else value != ""
            return _not(present) if (kind == "blank") != negated else present
        negated = self.take("NOT")
        if self.take("IN"):
            return self.listed(value, negated=negated)
        if negated:
            raise _NotRead
        for operator in ("=", "==", "!=", "=~", "!~"):
            if self.take(operator):
                return self.compared(operator, value, self.word())
        return None if value is None else value not in ("", "false")

    def listed(self, value: str | None, *, negated: bool) -> _Truth:
        if not self.take("("):
            raise _NotRead
        names = [_unquoted(self.word(), _QUOTES)]
        while self.take(","):
            names.append(_unquoted(self.word(), _QUOTES))
        if not self.take(")"):
            raise _NotRead
        return None if value is None else (value in names) != negated

    @staticmethod
    def compared(operator: str, value: str | None, written: str) -> _Truth:
        if value is None:
            return None
        if operator in ("=~", "!~"):
            found = re.search(_unquoted(written, _REGEX_MARKS), value)
            return (found is not None) == (operator == "=~")
        return (value == _unquoted(written, _QUOTES)) == (operator != "!=")


def holds(condition: str, run: Mapping[str, str]) -> bool | None:
    """Whether a condition holds in a run (its `type`, `branch`, `tag`...); None when that is not known."""
    try:
        return _Condition(condition, run).evaluate()
    except (_NotRead, re.error):
        return None


__all__ = ["holds"]
