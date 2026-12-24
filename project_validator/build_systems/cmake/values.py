"""CMake values: what a variable holds, and what an argument expands to.

A value is a sequence of `Item`s, each with the builds it is in (variables set under conditions). Expanding `${NAME}`
gives each possible value with its builds. A variable the project never sets (an option, a cache variable) stays
`${NAME}`, so conditions can name it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import groupby

from project_validator import policy_tables
from project_validator.facts import Origin
from project_validator.facts.conditions import ALWAYS, Condition, both, either, negated

# The most values followed per argument; the rest are dropped.
MOST_VALUES: int = policy_tables.load("limits")["cmake"]["most_values"]


@dataclass(frozen=True, slots=True)
class Item:
    """An element of a variable's value, in the builds `when` names, and where it was set (None: by CMake)."""

    text: str
    when: Condition = ALWAYS
    origin: Origin | None = None


type Lookup = Callable[[str], tuple[Item, ...] | None]
"""A variable's value; None when it is not set."""


@dataclass(frozen=True, slots=True)
class Value:
    """A value an argument takes, in the builds `when` names, and where its variable was set; `choice` is its index
    among the argument's values (0: the one the project sets)."""

    text: str
    when: Condition = ALWAYS
    origin: Origin | None = None
    choice: int = 0
    # Index of the quoted argument it belongs to (always one argument); -1 for unquoted ones.
    argument: int = -1


_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "0": "\0"}
# Stands in for an escaped `\;`, which does not separate list elements, until the list is split.
ESCAPED_SEMICOLON = ""
_START = re.compile(r"\$(?:ENV|CACHE)?\{|\\.", re.DOTALL)


def reference(name: str) -> str:
    """How a variable that is not set is kept: as written."""
    return f"${{{name}}}"


_REFERENCE = re.compile(r"\$\{([^${}]+)\}")


def referenced(text: str) -> str | None:
    """The variable `text` is the unexpanded reference of, if it is one."""
    match = _REFERENCE.fullmatch(text)
    return match[1] if match else None


def _closing(text: str, start: int) -> int:
    """The position of the brace closing the reference whose name starts at `start`, nested references skipped."""
    depth = 1
    for position in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[position], 0)
        if depth == 0:
            return position
    return -1


def _variable(name: str, kind: str, lookup: Lookup) -> list[Value]:
    if kind != "${":
        return [Value(f"{kind}{name}}}")]  # the environment and the cache are not known
    items = lookup(name)
    if items is None:
        return [Value(reference(name))]
    values = [
        Value(";".join(item.text for item in group), when, next(iter(group), Item("")).origin)
        for when, group in ((when, list(group)) for when, group in groupby(items, key=lambda item: item.when))
    ]
    # Where the project does not set it, configuring may (`-DNAME=value`).
    rest = negated(either(*(value.when for value in values)))
    return [*values, Value(reference(name), rest)] if rest else values


def _origin(prefix: Value, suffix: Value) -> Origin | None:
    """Where a value was set: the variable's place if taken whole, else where it is joined (None: the command)."""
    if not suffix.text:
        return prefix.origin
    return suffix.origin if not prefix.text else None


def _combined(prefixes: list[Value], suffixes: list[Value]) -> list[Value]:
    found = [
        Value(prefix.text + suffix.text, when, _origin(prefix, suffix))
        for prefix in prefixes
        for suffix in suffixes
        if (when := both(prefix.when, suffix.when))
    ]
    return found[:MOST_VALUES]


def expanded(text: str, lookup: Lookup) -> list[Value]:
    """The values `text` takes once its references and escapes are expanded."""
    values = [Value("")]
    position = 0
    for match in _START.finditer(text):
        if match.start() < position:
            continue
        literal = text[position : match.start()]
        if match[0].startswith("\\"):
            values = _combined(values, [Value(literal + _escaped(match[0][1]))])
            position = match.end()
            continue
        end = _closing(text, match.end())
        if end < 0:
            break
        names = expanded(text[match.end() : end], lookup)
        found = [
            Value(value.text, both(name.when, value.when), value.origin or name.origin)
            for name in names
            for value in _variable(name.text, match[0], lookup)
        ]
        values = _combined(_combined(values, [Value(literal)]), found)
        position = end + 1
    return _combined(values, [Value(text[position:])])


def _escaped(character: str) -> str:
    if character == ";":
        return ESCAPED_SEMICOLON
    return _ESCAPES.get(character, character)


def elements(text: str) -> Iterator[str]:
    """The non-empty elements of a list, split at semicolons outside generator expressions (`$<...>`)."""
    depth, start = 0, 0
    for position, character in enumerate(text):
        if text.startswith("$<", position):
            depth += 1
        elif character == ">" and depth:
            depth -= 1
        elif character == ";" and not depth:
            if element := text[start:position]:
                yield element.replace(ESCAPED_SEMICOLON, ";")
            start = position + 1
    if element := text[start:]:
        yield element.replace(ESCAPED_SEMICOLON, ";")


def by_argument(words: list[Value]) -> list[list[Value]]:
    """`words` grouped by argument: values an argument takes in other builds (set in both `if()` branches) follow
    the first."""
    arguments: list[list[Value]] = []
    for word in words:
        if word.choice == 0 or not arguments:
            arguments.append([word])
        else:
            arguments[-1].append(word)
    return arguments


__all__ = [
    "ESCAPED_SEMICOLON",
    "Item",
    "Lookup",
    "Value",
    "by_argument",
    "elements",
    "expanded",
    "reference",
    "referenced",
]
