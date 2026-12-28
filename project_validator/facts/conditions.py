"""Conditions: the builds something applies to, as a multi-valued decision diagram.

A build is its value of each dimension (compiler, platform, configuration, language; see `DIMENSIONS`) plus whether
each requirement the build system cannot decide holds (`ENABLE_WARNINGS`, a compiler check). A `Condition` is a set of
builds, kept as a reduced, shared decision diagram: dimensions first, one branch per value, then requirements. Equal
conditions are the same node, and negation, union and intersection stay cheap however many branches a build file has.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby

from project_validator import policy_tables
from project_validator.build_configurations import BUILD_TYPE_KINDS

# Each dimension's starting values; "other" stands for every value not named. A profile adds its compiler or language
# with `extend` at import; a condition made before a value was added treats it as "other".
OTHER = "other"
# Emscripten is a compiler, and a platform of its own: its builds run in WebAssembly, wherever it runs (#725).
EMSCRIPTEN = "emscripten"
COMPILERS = ("gcc", "clang", "appleclang", "msvc", "intel", "flang", EMSCRIPTEN, OTHER)
PLATFORMS = ("linux", "macos", "windows", EMSCRIPTEN, OTHER)
CONFIGURATIONS = (*BUILD_TYPE_KINDS, OTHER)
LANGUAGES = ("C", "C++", "CUDA", "Objective-C", "Objective-C++", "Fortran", "Assembly", OTHER)
_VALUES: dict[str, list[str]] = {
    "compilers": list(COMPILERS),
    "platforms": list(PLATFORMS),
    "configurations": list(CONFIGURATIONS),
    "languages": list(LANGUAGES),
}
# Index of "other" in each dimension; values added later come after it.
_OTHER_INDEX = {name: values.index(OTHER) for name, values in _VALUES.items()}


def extend(dimension: str, *values: str) -> None:
    """Add `values` to `dimension`, after "other" (a profile's compiler or language)."""
    known = _VALUES[dimension]
    known += [value for value in values if value not in known]


class _Dimensions(Mapping[str, tuple[str, ...]]):
    """Each dimension's values, as known now."""

    def __getitem__(self, name: str) -> tuple[str, ...]:
        return tuple(_VALUES[name])

    def __iter__(self) -> Iterator[str]:
        return iter(_VALUES)

    def __len__(self) -> int:
        return len(_VALUES)


DIMENSIONS: Mapping[str, tuple[str, ...]] = _Dimensions()
NOT = "NOT "
# At most this many disjuncts are written out for one condition.
MOST_DISJUNCTS: int = policy_tables.load("limits")["conditions"]["most_disjuncts"]

# While `bounded`, one reader step (a build file command) adds at most this many nodes: a diagram can grow
# exponentially with badly ordered requirements (upstream #469).
MOST_NODES: int = policy_tables.load("limits")["conditions"]["most_nodes"]

_FALSE, _TRUE = 0, 1
_DIMENSION_NAMES = tuple(_VALUES)
_BOOLEAN = (False, True)


class _Diagram:
    """The shared nodes: each is (variable, children), one child per value of the variable, reduced and unique."""

    def __init__(self) -> None:
        self.nodes: list[tuple[int, tuple[int, ...]]] = [(-1, ()), (-1, ())]
        self.unique: dict[tuple[int, tuple[int, ...]], int] = {}
        self.requirements: dict[str, int] = {}
        self.names: list[str] = []
        self.memo: dict[tuple[str, int, int], int] = {}
        # While `bounded`: the reader's place, the node limit for its step, whether an operation is running, and how
        # many operations went past the limit.
        self.where: list[Callable[[], str]] = []
        self.limit: int | None = None
        self.operating = False
        self.approximations = 0

    def values(self, variable: int) -> tuple[object, ...]:
        return DIMENSIONS[_DIMENSION_NAMES[variable]] if variable < len(_DIMENSION_NAMES) else _BOOLEAN

    def canonical(self, variable: int, children: tuple[int, ...]) -> tuple[int, ...]:
        """Drop trailing children equal to "other"'s, so nodes made before and after a value was added match."""
        if variable >= len(_DIMENSION_NAMES):
            return children
        other = _OTHER_INDEX[_DIMENSION_NAMES[variable]]
        end = len(children)
        while end > other + 1 and children[end - 1] == children[other]:
            end -= 1
        return children[:end]

    def node(self, variable: int, children: tuple[int, ...]) -> int:
        children = self.canonical(variable, children)
        if all(child == children[0] for child in children):
            return children[0]
        key = (variable, children)
        if key not in self.unique:
            if self.operating and self.limit is not None and len(self.nodes) >= self.limit:
                raise _TooComplex
            self.unique[key] = len(self.nodes)
            self.nodes.append(key)
        return self.unique[key]

    def requirement(self, name: str) -> int:
        if name not in self.requirements:
            self.requirements[name] = len(_DIMENSION_NAMES) + len(self.names)
            self.names.append(name)
        return self.requirements[name]

    def variable(self, node: int) -> int:
        return self.nodes[node][0] if node > _TRUE else 1 << 30

    def child(self, node: int, variable: int, index: int) -> int:
        """`node`'s branch for the `index`th value of `variable` (itself, when it does not branch on `variable`)."""
        found, children = self.nodes[node]
        if found != variable:
            return node
        # A value named after the node was made branches as "other" does.
        return children[index] if index < len(children) else children[_OTHER_INDEX[_DIMENSION_NAMES[variable]]]

    def apply(self, operation: str, first: int, second: int) -> int:
        terminal = _terminal(operation, first, second)
        if terminal is not None:
            return terminal
        key = (operation, *sorted((first, second)))
        if key not in self.memo:
            variable = min(self.variable(first), self.variable(second))
            children = tuple(
                self.apply(operation, self.child(first, variable, index), self.child(second, variable, index))
                for index in range(len(self.values(variable)))
            )
            # The memo key is the hashable (operation, first, second) built above.
            self.memo[key] = self.node(variable, children)  # type: ignore[index]
        # The memo key is the hashable (operation, first, second) built above.
        return self.memo[key]  # type: ignore[index]

    def negate(self, node: int) -> int:
        if node <= _TRUE:
            return _TRUE - node
        key = ("not", node, node)
        if key not in self.memo:
            variable, children = self.nodes[node]
            self.memo[key] = self.node(variable, tuple(self.negate(child) for child in children))
        return self.memo[key]

    def operation(self, run: Callable[[], int]) -> Condition:
        """The condition `run` makes; while bounded, one past `MOST_NODES` becomes an unknown requirement instead."""
        if self.limit is None or self.operating:
            return Condition(run())
        self.operating = True
        try:
            return Condition(run())
        except _TooComplex:
            pass
        finally:
            self.operating = False
        self.approximations += 1
        return requiring(f"the builds at {self.where[-1]()} (too complex to follow)")


class _TooComplex(Exception):
    """An operation on conditions, while they are `bounded`, would add more than `MOST_NODES` nodes."""


def _terminal(operation: str, first: int, second: int) -> int | None:
    """The result of `operation` when one side decides it alone."""
    absorbing, neutral = (_FALSE, _TRUE) if operation == "and" else (_TRUE, _FALSE)
    if absorbing in (first, second):
        return absorbing
    if first in (neutral, second):
        return second
    return first if second == neutral else None


_DIAGRAM = _Diagram()


@dataclass(frozen=True, slots=True)
class Condition:
    """A set of builds (see the module's documentation); true when it holds in some build."""

    node: int

    def __bool__(self) -> bool:
        return self.node != _FALSE


ALWAYS = Condition(_TRUE)
NEVER = Condition(_FALSE)


def _applied(operation: str, start: int, conditions: Iterable[Condition]) -> int:
    node = start
    for condition in conditions:
        node = _DIAGRAM.apply(operation, node, condition.node)
    return node


def both(*conditions: Condition) -> Condition:
    """The builds every one of `conditions` holds in."""
    return _DIAGRAM.operation(lambda: _applied("and", _TRUE, conditions))


def either(*conditions: Condition) -> Condition:
    """The builds one of `conditions` holds in."""
    return _DIAGRAM.operation(lambda: _applied("or", _FALSE, conditions))


def negated(condition: Condition) -> Condition:
    """The builds `condition` does not hold in."""
    return _DIAGRAM.operation(lambda: _DIAGRAM.negate(condition.node))


@contextmanager
def bounded(where: Callable[[], str]) -> Iterator[None]:
    """Limit each reader step (since entry or the last `step()`) to `MOST_NODES` new nodes (upstream #469).

    An operation past the limit yields an unknown requirement, "the builds at `where()`" (`CMakeLists.txt:2197`),
    counted by `approximations` so the reader can note what it could not follow."""
    outer = _DIAGRAM.limit
    _DIAGRAM.where.append(where)
    step()
    try:
        yield
    finally:
        _DIAGRAM.where.pop()
        _DIAGRAM.limit = outer


def step() -> None:
    """While bounded, start a reader step with a fresh `MOST_NODES` allowance."""
    if _DIAGRAM.where:
        _DIAGRAM.limit = len(_DIAGRAM.nodes) + MOST_NODES


def approximations() -> int:
    """How many operations on conditions have gone past `MOST_NODES` while bounded."""
    return _DIAGRAM.approximations


type Choices[T] = list[tuple[T, Condition]]
"""The values something takes (a variable set in branches), each with the builds it takes it in."""
# At most this many values of one thing are followed; the rest are left out.
MOST_CHOICES: int = policy_tables.load("limits")["conditions"]["most_choices"]


def assigned[T](old: Choices[T] | None, new: Choices[T], when: Condition) -> Choices[T]:
    """A variable's values once it is set to `new` in the builds `when` names; other builds keep `old`."""
    kept = [(value, held) for value, other in old or () if (held := both(other, negated(when)))]
    return [*kept, *((value, held) for value, other in new if (held := both(other, when)))][:MOST_CHOICES]


def combined[T](*choices: Choices[T]) -> Iterator[tuple[tuple[T, ...], Condition]]:
    """Each combination of the values of several things, in the builds all of them take it in."""
    found: list[tuple[tuple[T, ...], Condition]] = [((), ALWAYS)]
    for values in choices:
        found = [
            ((*chosen, value), held) for chosen, when in found for value, other in values if (held := both(when, other))
        ][:MOST_CHOICES]
    return iter(found)


def only(dimension: str, values: Iterable[str]) -> Condition:
    """The builds whose `dimension` takes one of `values`."""
    allowed = frozenset(values)
    variable = _DIMENSION_NAMES.index(dimension)
    if unknown := allowed - set(_VALUES[dimension]):
        raise ValueError(f"{', '.join(sorted(unknown))} not among the {dimension}; a profile adds it with extend()")
    return Condition(_DIAGRAM.node(variable, tuple(int(value in allowed) for value in DIMENSIONS[dimension])))


def known_value(dimension: str, value: str) -> str:
    """`value` as the dimension names it: one it does not name is "other"."""
    return value if value in DIMENSIONS[dimension] else OTHER


def requiring(requirement: str) -> Condition:
    """The builds in which `requirement`, a condition the build system cannot decide, holds."""
    return Condition(_DIAGRAM.node(_DIAGRAM.requirement(requirement), (_FALSE, _TRUE)))


type Path = tuple[tuple[str, frozenset[str]], ...]
"""A path to the builds a condition holds in: the values allowed of each dimension, and the requirements that hold
(`"X"`) or do not (`"NOT X"`), written as dimension "requires"."""


def _branches(node: int) -> Iterator[tuple[tuple[str, frozenset[str]], int]]:
    """Each distinct branch of `node`: what it allows (a dimension's values, or a requirement), and where it leads."""
    variable, children = _DIAGRAM.nodes[node]
    if variable < len(_DIMENSION_NAMES):
        dimension = _DIMENSION_NAMES[variable]
        values = DIMENSIONS[dimension]
        children = tuple(_DIAGRAM.child(node, variable, index) for index in range(len(values)))
        ordered = sorted(range(len(children)), key=children.__getitem__)
        for child, indexes in groupby(ordered, key=children.__getitem__):
            yield (dimension, frozenset(values[index] for index in indexes)), child
        return
    name = _DIAGRAM.names[variable - len(_DIMENSION_NAMES)]
    yield ("requires", frozenset({f"{NOT}{name}"})), children[0]
    yield ("requires", frozenset({name})), children[1]


def paths(condition: Condition) -> list[Path]:
    """The paths to the builds `condition` holds in, at most `MOST_DISJUNCTS` of them."""
    found: list[Path] = []
    pending: list[tuple[int, Path]] = [(condition.node, ())]
    while pending and len(found) < MOST_DISJUNCTS:
        node, path = pending.pop()
        if node == _TRUE:
            found.append(path)
        elif node != _FALSE:
            pending += ((child, (*path, step)) for step, child in _branches(node))
    return found


@dataclass(frozen=True, slots=True)
class Dimension:
    """How a build system names a dimension's values (CMake's `GNU`, Meson's `gcc`).

    A known identifier maps to one value or several (Meson's `clang` is Clang or Apple Clang); any other, such as
    those in `others`, means OTHER."""

    name: str
    identifiers: Mapping[str, str | tuple[str, ...]]
    others: tuple[str, ...] = ()
    case_sensitive: bool = True

    def named(self, test: Callable[[str], bool]) -> Condition:
        """The builds whose identifier passes `test`."""
        values = [
            value for identifier, found in self.identifiers.items() if test(identifier) for value in _values(found)
        ]
        return only(self.name, [*values, *([OTHER] if any(test(other) for other in self.others) else [])])

    def _same(self, known: str, identifier: str) -> bool:
        return known == identifier if self.case_sensitive else known.lower() == identifier.lower()

    def equal_to(self, identifier: str) -> Condition:
        if not any(self._same(known, identifier) for known in self.identifiers):
            return only(self.name, [OTHER])
        return self.named(lambda known: self._same(known, identifier))

    def listed(self, identifiers: Iterable[str]) -> Condition:
        return either(*(self.equal_to(identifier) for identifier in identifiers))


def _values(found: str | tuple[str, ...]) -> tuple[str, ...]:
    return (found,) if isinstance(found, str) else found


__all__ = [
    "ALWAYS",
    "COMPILERS",
    "CONFIGURATIONS",
    "DIMENSIONS",
    "LANGUAGES",
    "MOST_CHOICES",
    "MOST_NODES",
    "NEVER",
    "NOT",
    "OTHER",
    "PLATFORMS",
    "Choices",
    "Condition",
    "Dimension",
    "approximations",
    "assigned",
    "both",
    "bounded",
    "combined",
    "either",
    "extend",
    "known_value",
    "negated",
    "only",
    "paths",
    "requiring",
    "step",
]
