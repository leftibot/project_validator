"""Compiler options and build settings from build files, each with the builds it applies to.

An option may apply only to some compilers (`if(MSVC)`), platforms, configurations, languages, or behind an
undecidable switch (`option(ENABLE_X)`). Each fact holds one disjunct (`Applies`) of its `Condition`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import product

from project_validator.facts import Fact, Origin
from project_validator.facts.conditions import DIMENSIONS, OTHER, Condition, both, only, paths


@dataclass(frozen=True, slots=True, kw_only=True)
class Applies:
    """The builds something applies to: allowed compilers, platforms, configurations and languages (None: any), and
    switches that must hold (`requires`)."""

    compilers: frozenset[str] | None = None
    platforms: frozenset[str] | None = None
    configurations: frozenset[str] | None = None
    languages: frozenset[str] | None = None
    requires: frozenset[str] = frozenset()

    def allowed(self, dimension: str) -> frozenset[str]:
        values = getattr(self, dimension)
        return frozenset(DIMENSIONS[dimension]) if values is None else values

    @property
    def unconditional(self) -> bool:
        """Whether it requires no undecidable switch."""
        return not self.requires

    def as_dict(self) -> dict[str, object]:
        """JSON-ready restricted dimensions; an open set (`if(NOT MSVC)`) is shown as `all but msvc`."""
        found: dict[str, object] = {}
        for dimension in DIMENSIONS:
            values: frozenset[str] | None = getattr(self, dimension)
            if values is None:
                continue
            left_out = sorted(set(DIMENSIONS[dimension]) - values)
            found[dimension] = f"all but {', '.join(left_out)}" if OTHER in values and left_out else sorted(values)
        if self.requires:
            found["requires"] = sorted(self.requires)
        return found


def _applies(path: Iterable[tuple[str, frozenset[str]]]) -> Applies:
    allowed: dict[str, frozenset[str]] = {}
    requires: set[str] = set()
    for dimension, values in path:
        if dimension == "requires":
            requires |= values
        else:
            allowed[dimension] = allowed.get(dimension, values) & values
    return Applies(
        compilers=allowed.get("compilers"),
        platforms=allowed.get("platforms"),
        configurations=allowed.get("configurations"),
        languages=allowed.get("languages"),
        requires=frozenset(requires),
    )


def _merged(first: Applies, second: Applies) -> Applies | None:
    """The union of two `Applies` that differ in one dimension only, else None."""
    if first.requires != second.requires:
        return None
    different = [dimension for dimension in DIMENSIONS if first.allowed(dimension) != second.allowed(dimension)]
    if len(different) != 1:
        return None
    union: frozenset[str] | None = first.allowed(different[0]) | second.allowed(different[0])
    if union == frozenset(DIMENSIONS[different[0]]):
        union = None
    # different[0] names one of the dimension fields, each a frozenset or None.
    return dataclasses.replace(first, **{different[0]: union})  # type: ignore[arg-type]


def _simpler(found: list[Applies]) -> list[Applies] | None:
    for first, second in product(found, found):
        if first is not second and (union := _merged(first, second)) is not None:
            return [*(applies for applies in found if applies is not first and applies is not second), union]
    return None


def disjuncts(condition: Condition) -> tuple[Applies, ...]:
    """`condition` as `Applies`, merging those that differ in one dimension."""
    found = list(dict.fromkeys(_applies(path) for path in paths(condition)))
    while (step := _simpler(found)) is not None:
        found = step
    return tuple(found)


def platforms_of(condition: Condition) -> frozenset[str]:
    """The platforms some build `condition` holds in."""
    return frozenset().union(*(applies.allowed("platforms") for applies in disjuncts(condition)))


def platform_only(added: Iterable[tuple[str, Condition]]) -> tuple[tuple[str, frozenset[str]], ...]:
    """The sources of those `added` (each with the condition it is added under) that only some platforms build, with
    those platforms (#694)."""
    platforms: dict[str, frozenset[str]] = {}
    for source, condition in added:
        platforms[source] = platforms.get(source, frozenset()) | platforms_of(condition)
    every = frozenset(DIMENSIONS["platforms"])
    return tuple((source, found) for source, found in platforms.items() if found != every)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompilerOption(Fact):
    """A compiler or linker option a build file sets.

    Definitions are written `-DNAME=value`. `target` None means every target the build file and those below define.
    `reaches` names the `BuildTarget`s the build applies it to (None: not worked out, as for Autotools).
    """

    build_system: str
    option: str
    applies: Applies
    target: str | None = None
    linking: bool = False
    reaches: frozenset[str] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildTarget(Fact):
    """Something a build compiles on its own (a CMake or Meson target), by `name`, defined in `directory`, with its
    `sources`. One that lists none of the project's files compiles those below `directory` no deeper target of the
    build holds, unless its sources are `settled`: then it compiles no file of the project (a dependency's sources).

    `requires`: the switches it is defined under, one set for each way to it: it is built where any set holds.
    `unread`: the entries of its sources that name no file (a variable nothing read sets, a generator expression):
    any file may stand behind one. With none, and some `sources`, they are all it compiles; None when its reader
    does not say. `roots`: the folders of the top-level CMakeLists.txt files that define it: a configure of one
    builds it. `platform_sources`: those of its sources only some platforms build, with those platforms (#694)."""

    build_system: str
    name: str
    directory: str
    sources: tuple[str, ...] = ()
    requires: tuple[frozenset[str], ...] = (frozenset(),)
    unread: tuple[str, ...] | None = None
    roots: tuple[str, ...] = ()
    platform_sources: tuple[tuple[str, frozenset[str]], ...] = ()

    @property
    def settled(self) -> bool:
        """Whether `sources` are all it compiles: it lists some, and each entry was read as a file."""
        return bool(self.sources) and self.unread == ()


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildSetting(Fact):
    """A build system setting and its value, such as `CMAKE_CXX_EXTENSIONS` or Meson's `werror`.

    A `default` is what an option or cache variable takes unless configured otherwise. `reaches` as for
    `CompilerOption`.
    """

    build_system: str
    name: str
    value: str
    applies: Applies
    target: str | None = None
    default: bool = False
    reaches: frozenset[str] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildUse(Fact):
    """Something a build file uses by name, for markers in policy tables (`policy/threads.toml`): a CMake `package`
    (`find_package`), linked `library` or `variable` (`${CMAKE_THREAD_LIBS_INIT}`), a Meson `dependency`, or a Bazel
    rule's `copts` or `linkopts` word; in the builds it `applies` to."""

    build_system: str
    kind: str
    name: str
    applies: Applies = Applies()


def implied_options(
    origin: Origin,
    build_system: str,
    by_compiler: Iterable[tuple[frozenset[str], tuple[str, ...]]],
    builds: Condition,
    target: str | None = None,
) -> Iterator[CompilerOption]:
    """The options a build setting passes each compiler in `builds` (`COMPILE_WARNING_AS_ERROR`: `-Werror`, `/WX`)."""
    for compilers, options in by_compiler:
        for applies in disjuncts(both(builds, only("compilers", compilers))):
            for option in options:
                yield CompilerOption(
                    origin=origin, build_system=build_system, option=option, applies=applies, target=target
                )


__all__ = ["Applies", "BuildSetting", "BuildTarget", "BuildUse", "CompilerOption", "disjuncts", "implied_options"]
