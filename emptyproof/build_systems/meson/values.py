"""Meson values, each in the builds it is in.

What the build decides (compiler, host, build type, options) is not known statically: a boolean is a `Truth` (the
builds it is true in), `cc.get_id()` is a `Symbol` that a comparison turns into a `Truth`, and anything else is
`Unknown`. Variables set in branches give `Choices`, each value with its builds. Array elements carry their own builds,
so `flags += ['-Wall']` in a branch adds one element instead of doubling the choices.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from emptyproof.facts import conditions
from emptyproof.facts.conditions import ALWAYS, NEVER, Condition, Dimension, both, either, requiring


@dataclass(frozen=True, slots=True)
class Truth:
    """A boolean: the builds it is true in."""

    when: Condition


@dataclass(frozen=True, slots=True)
class Symbol:
    """A value that names a dimension's value in each build (`cc.get_id()`), written `text`."""

    dimension: Dimension
    text: str


@dataclass(frozen=True, slots=True)
class Unknown:
    """A value that is not known (an option, a program's output), as written."""

    text: str


@dataclass(frozen=True, slots=True)
class Array:
    """An array: each element in the builds it is in."""

    items: tuple[tuple[Value, Condition], ...] = ()


@dataclass(frozen=True, slots=True)
class Dictionary:
    items: tuple[tuple[str, Value], ...] = ()


@dataclass(frozen=True, slots=True)
class Compiler:
    """`meson.get_compiler('cpp')`."""

    language: str


@dataclass(frozen=True, slots=True)
class File:
    """A file `files()` names: its path from the project's root, as Meson resolves it where `files()` is called."""

    path: str


@dataclass(frozen=True, slots=True)
class Object:
    """Another object (a target, a program, `meson`, `host_machine`), by what made it."""

    kind: str
    name: str = ""


type Value = str | int | Truth | Symbol | Unknown | Array | Dictionary | Compiler | File | Object
type Choices = conditions.Choices[Value]

TRUE, FALSE = Truth(ALWAYS), Truth(NEVER)


def single(value: Value) -> Choices:
    return [(value, ALWAYS)]


def truth(value: Value) -> Condition:
    """The builds in which a value, taken as a boolean, is true."""
    if isinstance(value, Truth):
        return value.when
    if isinstance(value, (Unknown, Symbol)):
        return requiring(value.text)
    return ALWAYS if value not in ("", 0, Array()) else NEVER


def holds(choices: Choices) -> Condition:
    """The builds in which an expression with these values is true."""
    return either(*(both(when, truth(value)) for value, when in choices))


def elements(choices: Choices) -> Iterator[tuple[Value, Condition]]:
    """The elements of an expression's values, flattened as Meson does in arguments, each in its builds."""
    for value, when in choices:
        if isinstance(value, Array):
            yield from elements([(item, both(when, held)) for item, held in value.items])
        else:
            yield value, when


def strings(choices: Choices) -> Iterator[tuple[str, Condition]]:
    return ((value, when) for value, when in elements(choices) if isinstance(value, str))


def array(values: Iterable[tuple[Value, Condition]]) -> Array:
    return Array(tuple((value, when) for value, when in values if when))


__all__ = [
    "FALSE",
    "TRUE",
    "Array",
    "Choices",
    "Compiler",
    "Dictionary",
    "File",
    "Object",
    "Symbol",
    "Truth",
    "Unknown",
    "Value",
    "array",
    "elements",
    "holds",
    "single",
    "strings",
    "truth",
]
