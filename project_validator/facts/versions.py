"""Language versions a project declares (upstream #412): supported (`requires-python`) or pinned (`.nvmrc`).
Shown beside the versions CI tests; never judged.

Profiles read them from files (`declared_version_reader`) or from recorded facts (`VersionsDeclared`, e.g. C++
standards from build settings).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from project_validator.components import known
from project_validator.facts import Fact, Facts, Origin
from project_validator.facts.manifests import load_toml, nested
from project_validator.facts.settings import SettingsReader, parsed_reader


@dataclass(frozen=True, slots=True, kw_only=True)
class DeclaredVersion(Fact):
    """A language version the project declares: one it supports, or, when pinned, the one its own work uses."""

    language: str
    version: str
    pinned: bool = False


# Reads a file's text into (version as written, pinned) pairs.
type Declares = Callable[[str], Iterable[tuple[str, bool]]]


def declared_version_reader(*, name: str, files: tuple[str, ...], language: str, declares: Declares) -> SettingsReader:
    """A reader of `language` versions from `files`; a file that does not parse declares nothing (its own tool reports
    that)."""

    def facts(path: str, found: list[tuple[str, bool]]) -> Iterator[Fact]:
        for version, pinned in found:
            if version := version.strip():
                yield DeclaredVersion(origin=Origin(path=path), language=language, version=version, pinned=pinned)

    return parsed_reader(name=name, files=files, parse=lambda text: list(declares(text)), facts=facts)


def pinned_file(text: str) -> Iterator[tuple[str, bool]]:
    """A pin-only file (`.nvmrc`): its first non-comment line."""
    lines = (line.strip() for line in text.splitlines())
    if first := next((line for line in lines if line and not line.startswith("#")), None):
        yield first, True


def toml_version(*paths: tuple[str, ...], pinned: bool = False) -> Declares:
    """The string at the first of `paths` (`("project", "requires-python")`) a TOML file has."""

    def declares(text: str) -> Iterator[tuple[str, bool]]:
        document = load_toml(text)
        for path in paths:
            if isinstance(found := nested(document, *path), str):
                yield found, pinned
                return

    return declares


@dataclass(frozen=True, slots=True, kw_only=True)
class VersionsDeclared:
    """Reads declared versions from facts already recorded (the C++ standard a build sets)."""

    name: str
    read: Callable[[Facts], Iterable[DeclaredVersion]]


def declared_versions(facts: Facts) -> tuple[DeclaredVersion, ...]:
    """Every version the project declares, from its files and its build facts."""
    from_facts = (version for reader in known(VersionsDeclared) for version in reader.read(facts))
    return tuple(dict.fromkeys((*facts.of(DeclaredVersion), *from_facts)))


__all__ = [
    "DeclaredVersion",
    "Declares",
    "VersionsDeclared",
    "declared_version_reader",
    "declared_versions",
    "pinned_file",
    "toml_version",
]
