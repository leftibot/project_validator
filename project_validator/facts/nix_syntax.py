"""The attribute paths a Nix module sets (`git-hooks.hooks.rustfmt.enable`), with one-word values.

Reads through nested, dotted and `rec` sets, `let … in`, `with …;` and function arguments. Computed values
(`lib.mkIf cond { … }`, a list) are not read into.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_TOKEN = re.compile(
    r"""
    (?P<space>\s+|\#[^\n]*|/\*.*?\*/)
    | (?P<string>"(?:\\.|\$\{[^}]*\}|[^"\\])*"|''(?:'''|''\$|''\\.|[^'])*?'')
    | (?P<word>[A-Za-z_][\w'-]*|[^\s{}\[\]();=.:"]+)
    | (?P<mark>[{}\[\]();=.:])
    """,
    re.VERBOSE | re.DOTALL,
)
_OPENING = {"{": "}", "[": "]", "(": ")"}
type Tokens = list[str]


def _tokens(text: str) -> list[str]:
    return [match[0] for match in _TOKEN.finditer(text) if match.lastgroup != "space"]


def _closing(tokens: Tokens, start: int) -> int:
    """The index of the bracket closing the one at `start`, or the end when it is not closed."""
    depth = 0
    for index in range(start, len(tokens)):
        if tokens[index] in _OPENING:
            depth += 1
        elif tokens[index] in _OPENING.values():
            depth -= 1
            if depth == 0:
                return index
    return len(tokens)


def _until(tokens: Tokens, start: int, ends: frozenset[str]) -> int:
    """The index of the first of `ends` from `start` outside brackets, `let … in` and `with …;`, or the end."""
    skip_to = start  # before it, and past the brackets, `let … in` and `with …;` already seen
    for index in range(len(tokens)):
        if index < skip_to:
            continue
        if tokens[index] in ends:
            return index
        if tokens[index] in _OPENING:
            skip_to = _closing(tokens, index) + 1
        elif tokens[index] == "let":
            skip_to = _until(tokens, index + 1, frozenset({"in"})) + 1
        elif tokens[index] == "with":
            skip_to = _until(tokens, index + 1, frozenset({";"})) + 1
    return len(tokens)


def _body(tokens: Tokens) -> Tokens:
    """An expression without its leading `let … in`, `with …;`, `rec` and function arguments (`{ pkgs, ... }:`,
    `pkgs:`)."""
    while tokens:
        if tokens[0] == "let":
            tokens = tokens[_until(tokens, 1, frozenset({"in"})) + 1 :]
        elif tokens[0] == "with":
            tokens = tokens[_until(tokens, 1, frozenset({";"})) + 1 :]
        elif tokens[0] == "rec":
            tokens = tokens[1:]
        elif tokens[0] == "{" and tokens[(end := _closing(tokens, 0)) + 1 : end + 2] == [":"]:
            tokens = tokens[end + 2 :]
        elif tokens[1:2] == [":"]:  # `pkgs:`
            tokens = tokens[2:]
        else:
            return tokens
    return tokens


def _name(token: str) -> str:
    return token[1:-1] if token.startswith('"') else token


def _value(tokens: Tokens, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], str]]:
    tokens = _body(tokens)
    if tokens and tokens[0] == "{" and _closing(tokens, 0) == len(tokens) - 1:
        yield from _bindings(tokens[1:-1], path)
    elif len(tokens) == 1:
        yield path, tokens[0]


def _bindings(tokens: Tokens, path: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], str]]:
    index = 0
    while index < len(tokens):
        end = _until(tokens, index, frozenset({";"}))
        binding = tokens[index:end]
        if binding and binding[0] != "inherit" and "=" in binding:
            equals = binding.index("=")
            names = tuple(_name(word) for word in binding[:equals] if word != ".")
            yield from _value(binding[equals + 1 :], path + names)
        index = end + 1


def attributes(text: str) -> Iterator[tuple[tuple[str, ...], str]]:
    """Each attribute path the module in `text` sets, with its value where that is one word."""
    return _value(_tokens(text), ())


__all__ = ["attributes"]
