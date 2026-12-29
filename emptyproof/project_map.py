"""The map of a project (languages, build systems, CI) that checks are written against."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from emptyproof.ecosystems import BuildSystem, build_systems, registered
from emptyproof.facts import Facts
from emptyproof.facts.jobs import Job
from emptyproof.facts.structure import (
    BuildFile,
    ContentLanguages,
    SourceFile,
    Unit,
    UnrecognisedSuffix,
    project_formats,
    project_languages,
    source_signal,
)
from emptyproof.job_configurations import configurations

if TYPE_CHECKING:
    from emptyproof.ci import CiAnalysis, CiFile
    from emptyproof.ci.defunct import Defunct


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """The deepest folder shared by a language's files in one top-level folder and role ("." for the root)."""

    directory: str
    role: str
    files: int

    def as_dict(self) -> dict[str, object]:
        return {"directory": self.directory, "role": self.role, "files": self.files}


@dataclass(frozen=True, slots=True, kw_only=True)
class LanguageFiles:
    """A language's or format's files: count, share of the project's files, and folders, most files first."""

    language: str
    files: int
    share: float
    places: tuple[Place, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "language": self.language,
            "files": self.files,
            "share": round(self.share, 4),
            "places": [place.as_dict() for place in self.places],
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectStructure:
    languages: frozenset[str]
    # Data formats (JSON, YAML) of the project's files, judged for hygiene only.
    formats: frozenset[str]
    build_systems: frozenset[str]
    # Ecosystem label -> the signals that recognised it.
    recognised_by: Mapping[str, tuple[str, ...]]
    # (suffix, file count) of files no ecosystem accounts for, most common first.
    unrecognised_suffixes: tuple[tuple[str, int], ...]
    # Other projects' sources (vendored, minified); they make no language the project's.
    vendored: tuple[str, ...]
    # One unit for most projects; several for a monorepo or mixed-language project.
    units: tuple[Unit, ...]
    ci_providers: tuple[str, ...]
    ci_files: tuple[str, ...]
    ci_jobs: tuple[Job, ...]
    # Defunct CI configurations, not judged as CI, as `Travis CI (.travis.yml)`.
    ci_defunct: tuple[str, ...] = ()
    # Where each language's and format's files are, most files first.
    files: tuple[LanguageFiles, ...] = ()

    @property
    def languages_and_formats(self) -> frozenset[str]:
        """Every name a check may apply to: the project's languages and data formats."""
        return self.languages | self.formats

    def as_dict(self) -> dict[str, object]:
        return {
            "languages": sorted(self.languages),
            "formats": sorted(self.formats),
            "build_systems": sorted(self.build_systems),
            "ecosystems": {label: list(signals) for label, signals in self.recognised_by.items()},
            "unrecognised_suffixes": [
                {"suffix": suffix, "files": count} for suffix, count in self.unrecognised_suffixes
            ],
            **({"vendored": list(self.vendored)} if self.vendored else {}),
            "units": [
                {
                    "directory": unit.directory,
                    "role": unit.role,
                    "build_systems": list(unit.build_systems),
                    "languages": sorted(unit.languages),
                    "formats": sorted(unit.formats),
                }
                for unit in self.units
            ],
            "ci": {
                "providers": list(self.ci_providers),
                "files": list(self.ci_files),
                "jobs": [_job_as_dict(job) for job in self.ci_jobs],
                **({"defunct": list(self.ci_defunct)} if self.ci_defunct else {}),
            },
            "files": [found.as_dict() for found in self.files],
        }


def _job_as_dict(job: Job) -> dict[str, object]:
    return {
        "name": job.name,
        "os": job.os,
        "compilers": sorted(job.compilers),
        "toolchains": sorted(map(str, job.toolchains)),
        "ecosystems": sorted(job.ecosystems),
        "configurations": sorted(map(str, job.configurations)),
    }


_GLOB_CHARACTERS = frozenset("*?[")


@dataclass(frozen=True, slots=True)
class BuildFiles:
    """The build files of every registered build system: exact names, file name globs and directory name globs."""

    names: Mapping[str, BuildSystem]
    globs: tuple[tuple[str, BuildSystem], ...]
    directories: tuple[tuple[str, BuildSystem], ...]

    def matches(self, path: str, read: Callable[[str], str] | None = None) -> list[tuple[str, BuildSystem]]:
        """(build file or directory, build system) for each build system `path` belongs to.

        Given `read`, a system whose `BuildSystem.recognised` rejects the file's text is left out.
        """
        posix = PurePosixPath(path)
        found = [(path, system) for system in (self.names.get(posix.name),) if system is not None]
        found += [(path, system) for glob, system in self.globs if fnmatchcase(posix.name, glob)]
        if read is not None:
            found = [
                (path, system)
                for path, system in found
                if system.recognised is None or system.recognised(path, read(path))
            ]
        parents = posix.parts[:-1]
        for depth, part in enumerate(parents):
            directory = "/".join(parents[: depth + 1])
            found += [(directory + "/", system) for glob, system in self.directories if fnmatchcase(part, glob)]
        return found


def build_files() -> BuildFiles:
    entries = [(name, system) for system in build_systems() for name in system.files]
    return BuildFiles(
        names={name: system for name, system in entries if not _GLOB_CHARACTERS & set(name)},
        globs=tuple(
            (name, system) for name, system in entries if _GLOB_CHARACTERS & set(name) and not name.endswith("/")
        ),
        directories=tuple((name[:-1], system) for name, system in entries if name.endswith("/")),
    )


def _found_signals(facts: Facts) -> Iterator[tuple[frozenset[str], str]]:
    """(languages, signal) in order: build files, source suffixes, content, then ambiguous suffixes (which count only
    once an ecosystem is recognised another way)."""
    for build in facts.of(BuildFile):
        kind = "build directory" if build.origin.path.endswith("/") else "build file"
        yield build.languages, f"{kind} {PurePosixPath(build.origin.path).name}"
    # (suffix, language, ambiguous) of the project's own sources, in order found.
    sources = dict.fromkeys(
        (source_signal(source.path), source.language, source.ambiguous)
        for source in facts.of(SourceFile)
        if source.language is not None and not source.vendored
    )
    for suffix, language in sorted((suffix, language) for suffix, language, ambiguous in sources if not ambiguous):
        yield frozenset({language}), f"{suffix} files"
    yield from ((content.languages, "content") for content in facts.of(ContentLanguages))
    yield from ((frozenset({language}), f"{suffix} files") for suffix, language, ambiguous in sources if ambiguous)


def _signals(facts: Facts, names: frozenset[str]) -> dict[str, tuple[str, ...]]:
    """Ecosystem label -> signals, for ecosystems of `names` only (CMake's default C makes no C++ project C)."""
    signals: dict[str, dict[str, None]] = {}
    for languages, signal in _found_signals(facts):
        for ecosystem in registered():
            if ecosystem.languages & languages & names:
                signals.setdefault(ecosystem.label, {})[signal] = None
    return {label: tuple(found) for label, found in signals.items()}


def _shared_directory(paths: list[str]) -> str:
    """The deepest folder every one of `paths` is in ("." for the root)."""
    parents = [PurePosixPath(path).parent.parts for path in paths]
    shared: list[str] = []
    for parts in zip(*parents, strict=False):
        if len(set(parts)) != 1:
            break
        shared.append(parts[0])
    return "/".join(shared) or "."


def language_files(sources: Iterable[SourceFile], names: frozenset[str]) -> tuple[LanguageFiles, ...]:
    """Where the project's own files of each of `names` are, grouped by top-level folder and role."""
    grouped: dict[str, dict[tuple[str, str], list[str]]] = defaultdict(lambda: defaultdict(list))
    for source in sources:
        if source.language in names and not source.vendored:
            parts = PurePosixPath(source.path).parts
            top = parts[0] if len(parts) > 1 else "."
            grouped[source.language][top, source.role].append(source.path)
    total = sum(len(paths) for groups in grouped.values() for paths in groups.values())
    found = []
    for language, groups in grouped.items():
        places = sorted(
            (
                Place(directory=_shared_directory(paths), role=role, files=len(paths))
                for (_, role), paths in groups.items()
            ),
            key=lambda place: (-place.files, place.directory),
        )
        files = sum(place.files for place in places)
        found.append(LanguageFiles(language=language, files=files, share=files / total, places=tuple(places)))
    return tuple(sorted(found, key=lambda language: (-language.files, language.language)))


def map_project(
    facts: Facts, ci_files: tuple[CiFile, ...], analysis: CiAnalysis, defunct: Sequence[Defunct] = ()
) -> ProjectStructure:
    """The project map over the structure facts and CI, with the `defunct` CI listed apart."""
    vendored = [source.path for source in facts.of(SourceFile) if source.vendored]
    languages, formats_ = project_languages(facts), project_formats(facts)
    return ProjectStructure(
        languages=languages,
        formats=formats_,
        build_systems=frozenset(build.build_system for build in facts.of(BuildFile)),
        recognised_by=_signals(facts, languages | formats_),
        unrecognised_suffixes=tuple((found.suffix, found.files) for found in facts.of(UnrecognisedSuffix)),
        vendored=tuple(vendored),
        units=facts.of(Unit),
        ci_providers=tuple(dict.fromkeys(ci_file.provider.name for ci_file in ci_files)),
        ci_files=tuple(ci_file.path for ci_file in ci_files),
        # With the sanitizers the build files' options turn on, as the checks judge them.
        ci_jobs=tuple(replace(job, configurations=configurations(job, facts)) for job in analysis.jobs),
        ci_defunct=tuple(found.where() for found in defunct),
        files=language_files(facts.of(SourceFile), languages | formats_),
    )
