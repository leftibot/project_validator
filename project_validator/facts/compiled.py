"""Source files a build lists in no target (#717, docs/reading.md).

Said only of a build system whose reader says what it read of each target's sources (`BuildTarget.unread`), and of
a file no build file names (a command the reader does not know may compile it) and no source includes (it is
compiled there). A target whose sources were not all read may still compile one: the question says so.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.core import Project
from project_validator.facts import ConfigurationFile, Fact, Facts
from project_validator.facts.build import BuildTarget
from project_validator.facts.structure import BuildFile, SourceFile


@dataclass(frozen=True, slots=True, kw_only=True)
class Unlisted(Fact):
    """A source file (`origin`) that `build_system` compiles in no target."""

    build_system: str


def unlisted_facts(project: Project, facts: Facts) -> Iterator[Unlisted]:
    """Each source file of a kind a build compiles on its own that no target of a build system lists, when its reader
    says what it read of each target's sources (`BuildTarget.unread`), no build file names the file and no source
    includes it."""
    sources = [source for source in facts.of(SourceFile) if source.role != "vendored"]
    builds: dict[str, list[BuildTarget]] = {}
    for target in facts.of(BuildTarget):
        builds.setdefault(target.build_system, []).append(target)
    for build, targets in builds.items():
        left = _left(sources, targets)
        if left and all(target.unread is not None for target in targets):
            read = [project.read_text(path) for path in _build_files(build, facts)]
            found = _unnamed(project, left, read, sources)
            yield from (Unlisted(origin=source.origin, build_system=build) for source in found)


def _left(sources: list[SourceFile], targets: list[BuildTarget]) -> list[SourceFile]:
    """Those of `sources` of a kind a build compiles on its own (`policy/compiled_sources.toml`) that none of
    `targets` lists."""
    suffixes = frozenset(policy_tables.load("compiled_sources")["suffixes"])
    listed = {path for target in targets for path in target.sources}
    return [source for source in sources if PurePosixPath(source.path).suffix in suffixes and source.path not in listed]


def _unnamed(
    project: Project, left: list[SourceFile], read: list[str], sources: list[SourceFile]
) -> Iterator[SourceFile]:
    """Those of `left` that no text in `read` (the build files) names and none of `sources` includes."""
    included = _included(project.read_text(source.path) for source in sources)
    for source in left:
        name = PurePosixPath(source.path).name
        # The name as a whole path word: `util.cpp` and `metadata.c` do not name `util.c` and `data.c` (#813).
        named = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])")
        if not any(named.search(text) for text in read) and name not in included:
            yield source


def _build_files(build: str, facts: Facts) -> list[str]:
    """The files `build` reads, and every build system's build files: another's may compile a file too."""
    read = (found.origin.path for found in facts.of(ConfigurationFile) if found.reader == build)
    files = (found.origin.path for found in facts.of(BuildFile) if not found.origin.path.endswith("/"))
    return list(dict.fromkeys((*read, *files)))


_INCLUDE = re.compile(r'#\s*include\s*["<](?:[^">\n]*/)?(?P<name>[^">/\n]+)[">]')


def _included(code: Iterable[str]) -> frozenset[str]:
    """The names of the files the sources in `code` include."""
    return frozenset(found["name"] for text in code for found in _INCLUDE.finditer(text))


__all__ = ["Unlisted", "unlisted_facts"]
