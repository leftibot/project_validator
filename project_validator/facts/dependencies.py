"""Dependencies: where they are declared, which package manager resolves them, and where they are locked.

Settings readers record `Declared`, `Locked`, and `Application` or `Library` (which decides whether a lock is
required). A `PackageManager` says how its facts are judged.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from project_validator.components import known
from project_validator.facts import Command, Fact, Origin
from project_validator.facts.paths import directory_of
from project_validator.facts.settings import Read, SettingsReader, unreadable


@dataclass(frozen=True, slots=True, kw_only=True)
class Declared(Fact):
    """A manifest that declares dependencies for a package manager.

    `direct` and `development` name them where readable (upstream #412); `direct` is None for a manifest written in
    code (setup.py, CMake). The project's own packages (path or workspace dependencies) are excluded.
    """

    manager: str
    direct: tuple[str, ...] | None = None
    development: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Locked(Fact):
    """A lockfile or setting that pins or verifies dependencies for its directory and those below."""

    manager: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Application(Fact):
    """A package that is an application, which should lock its dependencies."""

    manager: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Library(Fact):
    """A package that is a library, whose users resolve its dependencies."""

    manager: str


class Lock(enum.StrEnum):
    """When a lock is required: `always` (the lockfile is not published, so libraries commit one too), for
    `applications` only, or `never` (no lockfile exists)."""

    ALWAYS = "always"
    APPLICATIONS = "applications"
    NEVER = "never"


def _never(_command: Command) -> bool:
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class PackageManager:
    """A package manager and how its facts are judged.

    `applications_by_default`: an unclassified package is an application. `suggested`: offered to a project that
    declares no dependencies (C and C++ have no own manager). `verified_by`: a CI command that verifies dependencies.
    `vendor_outputs`: files that mark a vendored directory as the manager's output (`vendor/modules.txt`).
    """

    name: str
    languages: frozenset[str]
    lock: Lock = Lock.ALWAYS
    applications_by_default: bool = True
    lock_hint: str = ""
    suggested: bool = False
    verified_by: Callable[[Command], bool] = _never
    # Whether a lockfile deeper in a unit locks it (`requirements/dev.txt`), or only one beside or above it
    # (`cabal.project.freeze`).
    nested_locks: bool = True
    vendor_outputs: tuple[str, ...] = ()


def known_package_managers() -> tuple[PackageManager, ...]:
    """Every package manager defined by the build systems, shared tools or profiles."""
    return known(PackageManager)


type Recognise = Callable[[str, str], bool]
# A manifest's (direct, development) dependency names.
type Dependencies = tuple[Iterable[str], Iterable[str]]
type ListDependencies = Callable[[str, str], Dependencies]


def declared(origin: Origin, manager: str, text: str, lists: ListDependencies | None) -> Declared:
    """A `Declared` fact for the manifest at `origin`, with the dependencies `lists` reads."""
    if lists is None:
        return Declared(origin=origin, manager=manager)
    direct, development = lists(origin.path, text)
    return Declared(
        origin=origin,
        manager=manager,
        direct=tuple(sorted(set(direct))),
        development=tuple(sorted(set(development))),
    )


def _no(_path: str, _text: str) -> bool:
    return False


def _manifest(
    manager: str, declares: Recognise, application: Recognise, library: Recognise, lists: ListDependencies | None
) -> Read:
    def read(path: str, text: str) -> Iterator[Fact]:
        origin = Origin(path=path)
        try:
            found: list[Fact] = [declared(origin, manager, text, lists)] if declares(path, text) else []
            found += [
                kind(origin=origin, manager=manager)
                for kind, recognises in ((Application, application), (Library, library))
                if recognises(path, text)
            ]
        except ValueError as error:  # TOML and JSON parse errors are ValueErrors
            yield unreadable(manager, path, error)
            return
        yield from found

    return read


def manifest_reader(
    *,
    name: str,
    manager: str,
    files: tuple[str, ...],
    declares: Recognise,
    application: Recognise = _no,
    library: Recognise = _no,
    lists: ListDependencies | None = None,
) -> SettingsReader:
    """A reader of `manager`'s manifests: whether each declares dependencies (which, if `lists`), and is an
    application or library. An unparsable manifest is unknown."""
    return SettingsReader(name=name, files=files, read=_manifest(manager, declares, application, library, lists))


def lockfile_reader(*, manager: str, files: tuple[str, ...], name: str = "") -> SettingsReader:
    """A reader of `manager`'s lockfiles, which lock by being present."""
    return SettingsReader(
        name=name or f"{manager} lockfile",
        files=files,
        read=lambda path, _text: iter((Locked(origin=Origin(path=path), manager=manager),)),
    )


def managers_of(language: str, managers: Iterable[PackageManager]) -> tuple[PackageManager, ...]:
    return tuple(manager for manager in managers if language in manager.languages)


__all__ = [
    "Application",
    "Declared",
    "Dependencies",
    "Library",
    "ListDependencies",
    "Lock",
    "Locked",
    "PackageManager",
    "declared",
    "directory_of",
    "known_package_managers",
    "lockfile_reader",
    "managers_of",
    "manifest_reader",
]
