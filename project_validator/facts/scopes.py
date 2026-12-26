"""Where a build applies a practice setting: it counts for the code it reaches through the build's own scoping. In a
unit it counts when it reaches a target compiling the language's files there; the files a target compiles without it
are `unset`, and their lines are absent (docs/rules.md section 4, #938).

Targets are `BuildTarget` facts: CMake and Meson targets, and packages a manifest stands for (`package_reader`: Cargo,
MSBuild). Code no known target compiles keeps every setting of the build, as before.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from project_validator.facts import Fact, Facts, Origin
from project_validator.facts.build import BuildTarget
from project_validator.facts.paths import directory_of
from project_validator.facts.settings import SettingsReader
from project_validator.facts.tools import owner, within

type Place = tuple[str, str]
"""A language and a unit."""


@dataclass(frozen=True, slots=True)
class Reached:
    """The targets of one build (`BuildTarget.build_system`) that a setting reaches."""

    build: str
    targets: frozenset[str]


def covering(reached: Iterable[Reached], at: Place, facts: Facts) -> frozenset[Reached]:
    """Those of `reached` that count at `at`: each reaching a target of its build compiling the language's files in
    the unit, and all of a build's when no target of it is known to compile them."""
    counted: set[Reached] = set()
    for each in reached:
        wanted = frozenset().union(*_files(each.build, facts).get(at, {}).values())
        if not wanted or each.targets & wanted:
            counted.add(each)
    return frozenset(counted)


def _by_build(reached: Iterable[Reached]) -> dict[str, frozenset[str]]:
    by_build: dict[str, set[str]] = {}
    for each in reached:
        by_build.setdefault(each.build, set()).update(each.targets)
    return {build: frozenset(targets) for build, targets in by_build.items()}


def unset(reached: Iterable[Reached], at: Place, facts: Facts) -> frozenset[str]:
    """The language's files in the unit that a target of a build compiles without the settings `reached` of that
    build: what it builds of them lacks the setting, so their lines do (#938)."""
    return frozenset(
        path
        for build, targets in _by_build(reached).items()
        for path, names in _files(build, facts).get(at, {}).items()
        if not names <= targets
    )


def without(reached: Iterable[Reached], at: Place, facts: Facts) -> frozenset[tuple[str, str]]:
    """(file, target) for each target of a build compiling the language's files in the unit that its settings
    `reached` miss: the targets those `unset` files lack the setting by (#727)."""
    return frozenset(
        (path, name)
        for build, targets in _by_build(reached).items()
        for path, names in _files(build, facts).get(at, {}).items()
        for name in names - targets
    )


def missed(reached: Iterable[Reached], at: Place, facts: Facts) -> frozenset[str]:
    """The language's files in the unit that no build runs a tool on (`reached`: the targets of each build it runs
    on): those a build compiles that no target running it compiles, in any build. A file one target of one build runs
    it on is analysed; a build that compiles no file there misses none."""
    compiled: set[str] = set()
    analysed: set[str] = set()
    for build, targets in _by_build(reached).items():
        for path, names in _files(build, facts).get(at, {}).items():
            compiled.add(path)
            if names & targets:
                analysed.add(path)
    return frozenset(compiled - analysed)


def applied[T](found: Iterable[T], reached: Callable[[T], Reached | None], at: Place, facts: Facts) -> tuple[T, ...]:
    """Those of `found` that count at `at`: each the build does not scope (`reached` None), and those `covering`
    keeps."""
    scoped = [(each, reached(each)) for each in found]
    counted = covering((where for _each, where in scoped if where is not None), at, facts)
    return tuple(each for each, where in scoped if where is None or where in counted)


def unset_by[T, U](
    found: Iterable[T],
    reached: Callable[[T], Reached | None],
    at: Place,
    facts: Facts,
    files: Callable[[Iterable[Reached], Place, Facts], frozenset[U]],
) -> frozenset[U]:
    """The files at `at` that `found` (as `applied` keeps them) leaves without the setting: none when the build does
    not scope one of them (it reaches all the code), else those `files` names (`unset`, or `missed` for a tool)."""
    scoped = [reached(each) for each in found]
    if not scoped or None in scoped:
        return frozenset()
    return files((each for each in scoped if each is not None), at, facts)


def joined(found: Iterable[Reached | None]) -> Reached | None:
    """What settings of one build reach together: None when one of them is not scoped, or none is given."""
    found = tuple(found)
    if not found or None in found:
        return None
    reached = [each for each in found if each is not None]
    return Reached(reached[0].build, frozenset().union(*(each.targets for each in reached)))


def _files(build: str, facts: Facts) -> Mapping[Place, Mapping[str, frozenset[str]]]:
    def compute() -> Mapping[Place, Mapping[str, frozenset[str]]]:
        return _places([target for target in facts.of(BuildTarget) if target.build_system == build], facts)

    return facts.shared(f"targets of {build}", compute)


def own_sources(facts: Facts) -> dict[Place, tuple[str, ...]]:
    """Each language's own source files (not vendored or generated by another tool) in each unit."""
    from project_validator.facts.structure import SourceFile, Unit  # structure imports the ecosystems

    def build() -> dict[Place, tuple[str, ...]]:
        units = tuple(found.directory for found in facts.of(Unit))  # with none, `owner` gives "."
        found: dict[Place, list[str]] = {}
        for source in facts.of(SourceFile):
            if source.language and not source.vendored and not source.generator:
                unit = owner(directory_of(source.path), units)
                found.setdefault((source.language, unit), []).append(source.path)
        return {key: tuple(paths) for key, paths in found.items()}

    return facts.shared("source files by language and unit", build)  # pragma: no mutate (a cache key)


def _places(targets: list[BuildTarget], facts: Facts) -> dict[Place, dict[str, frozenset[str]]]:
    """Each language's own files (not vendored or generated by another tool) in each unit, with the targets compiling
    each."""
    own = {path: place for place, paths in own_sources(facts).items() for path in paths}
    found: dict[Place, dict[str, set[str]]] = {}
    for name, path in _compiled(targets, own):
        found.setdefault(own[path], {}).setdefault(path, set()).add(name)
    return {place: {path: frozenset(names) for path, names in files.items()} for place, files in found.items()}


def _compiled(targets: list[BuildTarget], own: Mapping[str, object]) -> Iterator[tuple[str, str]]:
    """Each target with each of the `own` files it compiles: its sources. One listing none of them compiles the
    files below it, or nothing of the project when its sources are settled (a dependency's, the build directory's)."""
    unknown: dict[str, list[str]] = {}
    for target in targets:
        known = [path for path in target.sources if path in own]
        yield from ((target.name, path) for path in known)
        if not known and not target.settled:
            unknown.setdefault(target.directory, []).append(target.name)
    directories = tuple(unknown)
    # Not mutated: a shortcut. With no such target the loop yields nothing, so `or True` here would change nothing.
    for path in own if unknown else ():  # pragma: no mutate
        yield from ((name, path) for name in unknown.get(owner(directory_of(path), directories), ()))


def package_reader(build: str, files: tuple[str, ...], package: re.Pattern[str] | None = None) -> SettingsReader:
    """A reader of manifests (`files`) recording each that `package` matches (any, if None) as a target named by its
    path: it compiles the files below it that no deeper manifest holds."""

    def read(path: str, text: str) -> Iterator[Fact]:
        if package is None or package.search(text):
            directory = directory_of(path)
            yield BuildTarget(origin=Origin(path=path), build_system=build, name=path, directory=directory)

    return SettingsReader(name=f"{build} packages", files=files, read=read)


def reached_below(build: str, facts: Facts, directory: str, *, below: bool) -> Reached:
    """The targets of `build` defined in `directory`, or with `below` also those under it."""
    found = (target for target in facts.of(BuildTarget) if target.build_system == build)
    names = (
        target.name
        for target in found
        if target.directory == directory or (below and within(target.directory, directory))
    )
    return Reached(build, frozenset(names))


@dataclass(slots=True)
class Links:
    """Which targets link which. A link passes the library's interface (its INTERFACE and PUBLIC settings) to the
    consumer's own compilation (`uses`) and on to the consumer's consumers (`passes`)."""

    edges: dict[str, list[tuple[str, bool, bool]]] = field(default_factory=dict)

    def add(self, consumer: str, library: str, *, uses: bool, passes: bool) -> None:
        self.edges.setdefault(library, []).append((consumer, uses, passes))

    def consumers(self, library: str) -> frozenset[str]:
        """The targets compiling with `library`'s interface: those linking it, or a target passing it on."""
        holders, pending = {library}, [library]
        while pending:
            for consumer, _uses, passes in self.edges.get(pending.pop(), ()):
                if passes and consumer not in holders:
                    holders.add(consumer)
                    pending.append(consumer)
        return frozenset(consumer for held in holders for consumer, uses, _passes in self.edges.get(held, ()) if uses)


__all__ = [
    "Links",
    "Place",
    "Reached",
    "applied",
    "covering",
    "joined",
    "missed",
    "own_sources",
    "package_reader",
    "reached_below",
    "unset",
    "unset_by",
    "without",
]
