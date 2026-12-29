"""Structure facts: source files and their languages or formats, build files, units, and what content shows.

The project map (`--map`) is a view over these facts.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TypedDict

from emptyproof import policy_tables
from emptyproof.core import Project
from emptyproof.ecosystems import Ecosystem, Kind, build_systems, families, formats, registered
from emptyproof.ecosystems.model import C_FAMILY
from emptyproof.facts import Fact, Facts, Origin
from emptyproof.facts.auxiliary import (
    TOOL_WRITTEN,
    AuxiliaryCode,
    NamedCode,
    Selectors,
    UnreadOwnCode,
    measured_as,
)
from emptyproof.facts.licenses import SPDX_IDENTIFIER
from emptyproof.facts.paths import directory_of
from emptyproof.facts.roles import AUXILIARY_UNITS, fixture_data, role
from emptyproof.facts.tools import owner, within

# Suffixes of files that are never source code (documents, media, archives, binaries, plain data). They, and editor
# backups (`main.cpp~`), are never reported as unrecognised.
NOT_SOURCE_SUFFIXES = frozenset(
    {
        *(".md", ".markdown", ".rst", ".txt", ".adoc", ".dox", ".pdf", ".html", ".htm"),
        *(".css", ".scss", ".sass", ".less", ".map"),
        *(".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".bmp", ".mp3", ".mp4", ".wav"),
        *(".ttf", ".otf", ".woff", ".woff2"),
        *(".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".tar", ".whl", ".jar"),
        *(".exe", ".dll", ".so", ".dylib", ".a", ".o", ".obj", ".lib", ".pdb", ".class", ".pyc"),
        *(".ini", ".cfg", ".conf", ".csv", ".tsv", ".lock", ".env"),
        *(".log", ".diff", ".patch", ".orig", ".bak", ".swp"),
        # Templates (config.h.in) can belong to any language.
        ".in",
        # Lock files, test plans and data tools write or read; templates; cheatsheets and AsciiDoc.
        *(".freeze", ".resolved", ".xctestplan", ".rda", ".rds", ".rdata", ".win"),
        *(".eex", ".heex", ".leex", ".tftpl", ".tpl", ".cheatmd", ".asciidoc"),
    }
)
# Java's service-provider files are named after the interface they implement (`com.example.Spi`).
_SERVICE_PROVIDERS = "META-INF/services/"
# Suffixes of languages build files name but no profile reads (CMake's `LANGUAGES CUDA`).
BUILT_LANGUAGE_SUFFIXES = {"CUDA": (".cu", ".cuh")}
# Hidden top-level configuration directories. Format files there count; language files do not (a script in
# `.github/scripts` makes no language the project's).
CONFIGURATION_DIRECTORIES = frozenset(policy_tables.load("roles")["directories"]["ci"])
# The hidden directories walked for the project's files: all but those holding no project code (rules §3, §4, #810).
PRODUCT_HIDDEN = frozenset({"*", *(f"!{name}" for name in policy_tables.load("hidden_directories")["not_project"])})


@dataclass(frozen=True, slots=True, kw_only=True)
class SourceFile(Fact):
    """A source file, with its language or format and its role.

    `language` is None for a file that adds no language (a `.h` in a C++ project). `ambiguous` files count once their
    ecosystem is recognised another way; vendored files make no language the project's."""

    language: str | None
    ambiguous: bool = False
    role: str = "product"
    # Line count, to weigh a language's share of what a tool reaches (upstream #333); 0 for vendored code.
    lines: int = 0
    # The outside generator (protoc, SWIG) its first lines name; a tool may exclude such code (upstream #333). "" for
    # hand-written code or the project's own generator.
    generator: str = ""
    # The license its SPDX header names, or "" (upstream #412).
    license: str = ""

    @property
    def path(self) -> str:
        return self.origin.path

    @property
    def vendored(self) -> bool:
        return self.role == "vendored"


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildFile(Fact):
    """A build file (or build directory, ending in `/`) of a build system, and the languages it builds."""

    build_system: str
    languages: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class ContentLanguages(Fact):
    """Languages or formats an ecosystem's probe found in file content, where file names cannot show them."""

    ecosystem: str
    languages: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Unit(Fact):
    """A part of the project built on its own ("." for the root), with its build systems, languages and formats.

    A unit is the outermost directory with a build system's files, or a workspace member a build file declares (npm,
    Cargo, uv, go.work). Sources outside every unit, and languages only content shows, belong to the root unit.
    Vendored code and code `--auxiliary` names add no language. Each unit is judged on its own.
    """

    build_systems: tuple[str, ...]
    languages: frozenset[str]
    formats: frozenset[str] = frozenset()
    # What the unit is for, by its directory (see `role`).
    role: str = "product"
    # For a test unit, the units it tests (path dependencies and its enclosing unit; upstream #230); empty: all.
    tests: tuple[str, ...] = ()

    @property
    def directory(self) -> str:
        return self.origin.path


@dataclass(frozen=True, slots=True, kw_only=True)
class CodeElsewhere(Fact):
    """A unit with no sources of its own, whose build files take all their code from elsewhere in the project.

    Example: a Polylith project's bricks (see `Ecosystem.code_elsewhere`). The code is tested where it lives."""

    # The directories its code is taken from.
    taken_from: tuple[str, ...]

    @property
    def directory(self) -> str:
        return self.origin.path


@dataclass(frozen=True, slots=True, kw_only=True)
class UnrecognisedSuffix(Fact):
    """A suffix of source-like files that no ecosystem accounts for, and how many files have it."""

    suffix: str
    files: int


def _build_files(project: Project, files: list[str]) -> Iterator[tuple[BuildFile | None, str]]:
    """For each build-system file: its build file (None if already shown) and the file's path."""
    from emptyproof.project_map import build_files

    known, seen = build_files(), set()
    # Build files another build system generates (erlang.mk's rebar.config) show no build.
    generated = {
        posixpath.join(posixpath.dirname(path), name)
        for path in files
        for _, system in known.matches(path)
        for name in system.generates
    }
    for path in files:
        if path in generated:
            yield None, path
            continue
        for build_file, system in known.matches(path, project.read_text):
            if (build_file, system.name) in seen or not _builds_code(build_file, system.sources, files):
                yield None, path
                continue
            seen.add((build_file, system.name))
            declared: frozenset[str] = frozenset()
            directory = build_file.endswith("/")  # pragma: no mutate (only Xcode's are directories; it declares none)
            if not directory and system.declared_languages:
                declared = system.declared_languages(path, project.read_text(path))
            languages = system.languages | declared
            yield BuildFile(origin=Origin(path=build_file), build_system=system.name, languages=languages), path


def _builds_code(build_file: str, suffixes: tuple[str, ...], files: list[str]) -> bool:
    """Whether a build file has code with one of `suffixes` in its directory or below, as its build system needs; any
    build file does when it needs none (`BuildSystem.sources`)."""
    directory = posixpath.dirname(build_file)
    below = f"{directory}/" if directory else ""
    return not suffixes or any(path.startswith(below) and path.endswith(suffixes) for path in files)


def _source_suffixes() -> dict[str, tuple[str, Kind]]:
    """Suffix -> (language or format, kind)."""
    return {
        suffix: (name, ecosystem.kind)
        for ecosystem in registered()
        for suffix, name in (ecosystem.source_suffixes or {}).items()
    }


def _source_names() -> tuple[tuple[str, str, Kind], ...]:
    """(file name pattern, language or format, kind) for sources recognised by name."""
    return tuple(
        (pattern, name, ecosystem.kind)
        for ecosystem in registered()
        for pattern, name in (ecosystem.source_names or {}).items()
    )


def _by_name(path: str) -> tuple[str, str, Kind] | None:
    """The name pattern entry matching `path`, or None."""
    name = PurePosixPath(path).name
    if any(fnmatchcase(name, pattern) for ecosystem in registered() for pattern in ecosystem.not_source_names):
        return None
    return next((found for found in _source_names() if fnmatchcase(name, found[0])), None)


def source_languages() -> Callable[[str], str | None]:
    """A lookup of a path's language or format (by suffix, else by name), or None."""
    suffixes = _source_suffixes()

    def language(path: str) -> str | None:
        if (found := suffixes.get(PurePosixPath(path).suffix)) is not None:
            return found[0]
        named = _by_name(path)
        return named[1] if named is not None else None

    return language


def source_signal(path: str) -> str:
    """What recognises the source at `path`: its suffix, or else its name pattern (`Dockerfile.*`)."""
    suffix = PurePosixPath(path).suffix
    if suffix in _source_suffixes() or (found := _by_name(path)) is None:
        return suffix
    return found[0]


def _ambiguous(
    project: Project,
    files: list[str],
    confirmed: list[Ecosystem],
    sources: Iterable[SourceFile],
    declared: frozenset[str],
) -> Iterator[SourceFile]:
    """Sources with a suffix the `confirmed` ecosystems claim ambiguously.

    A file claimed for several languages (a `.h`) takes the language of the sources around it."""
    claims: dict[str, list[str | None]] = {}
    for ecosystem in confirmed:
        for suffix, language in sorted((ecosystem.ambiguous_suffixes or {}).items()):
            for path in files:
                if PurePosixPath(path).suffix == suffix:
                    claims.setdefault(path, []).append(language)
    neighbours = _Neighbours(sources)
    for path, candidates in claims.items():
        named = list(dict.fromkeys(language for language in candidates if language is not None))
        language = named[0] if len(named) == 1 else neighbours.language(path, named, declared) if named else None
        purpose, lines = _role_and_lines(project, path, language)
        yield SourceFile(
            origin=Origin(path=path),
            language=language,
            ambiguous=True,
            role=purpose,
            lines=lines,
            **_head(project, path, lines),
        )


class _Neighbours:
    """Counts of the project's own sources of each language below each directory."""

    def __init__(self, sources: Iterable[SourceFile]) -> None:
        self._below: dict[str, Counter[str]] = {}
        for source in sources:
            if source.language is not None and not source.vendored:
                for directory in _ancestors(source.path):
                    self._below.setdefault(directory, Counter())[source.language] += 1

    def language(self, path: str, candidates: list[str], declared: frozenset[str]) -> str:
        """The candidate with most sources under the nearest ancestor that has any (first on a tie).

        With none anywhere: the one candidate the build files `declared`, else the first."""
        for directory in _ancestors(path):
            counts = self._below.get(directory, Counter())
            if found := [language for language in candidates if counts[language]]:
                return max(found, key=lambda language: counts[language])
        only = [language for language in candidates if language in declared]
        return only[0] if len(only) == 1 else candidates[0]


def _ancestors(path: str) -> Iterator[str]:
    """The directories containing `path`, nearest first, ending with "."."""
    parent = PurePosixPath(path).parent
    while str(parent) != ".":
        yield str(parent)
        parent = parent.parent
    yield "."


def _own_sources(facts: Facts) -> Iterator[str]:
    """The language or format of each non-vendored source."""
    return (source.language for source in facts.of(SourceFile) if source.language is not None and not source.vendored)


def project_languages(facts: Facts) -> frozenset[str]:
    """The project's languages (not formats): from build files, own sources and content."""
    known = formats()
    own = {name for name in _own_sources(facts) if name not in known}
    built = {language for build in facts.of(BuildFile) for language in build.languages}
    return frozenset({*given_way(built, own), *own, *(name for name in _content_names(facts) if name not in known)})


def given_way(declared: Iterable[str], sources: Iterable[str]) -> set[str]:
    """The `declared` languages, with a family's languages giving way to its `sources` when there are any.

    CMake's project() enables C and C++ by default, and a TypeScript package.json's `main` names JavaScript; neither
    says what the code is written in."""
    declared, sources = set(declared), set(sources)
    for family in families():
        if sources & family:
            declared -= family - sources
    return declared


def _tool_configuration(sources: list[SourceFile]) -> Iterator[SourceFile]:
    """`sources`, where a tool config in a family language (`eslint.config.js`) adds no language if another language
    of the family has sources (TypeScript)."""
    patterns = {
        language: (ecosystem.tool_configuration, family)
        for ecosystem in registered()
        if ecosystem.tool_configuration and ecosystem.family
        for family in families()
        if ecosystem.languages <= family
        for language in ecosystem.languages
    }

    def configuration(source: SourceFile) -> bool:
        found = patterns.get(source.language or "")
        return found is not None and any(fnmatchcase(PurePosixPath(source.path).name, glob) for glob in found[0])

    own = {source.language for source in sources if not source.vendored and not configuration(source)}
    for source in sources:
        family = patterns[source.language or ""][1] if configuration(source) else frozenset()
        given = configuration(source) and bool(own & (family - {source.language}))
        yield replace(source, language=None) if given else source


def _content_names(facts: Facts) -> Iterator[str]:
    """The languages and formats the content probes found."""
    return (name for content in facts.of(ContentLanguages) for name in content.languages)


def project_formats(facts: Facts) -> frozenset[str]:
    """The formats of the project's own files or content."""
    known = formats()
    return frozenset(name for name in (*_own_sources(facts), *_content_names(facts)) if name in known)


# Editor settings in a language's syntax (Emacs): settings, not sources.
_EDITOR_SETTINGS = frozenset({".dir-locals.el", ".dir-locals-2.el"})
# mdl's `.mdlrc` names its rules file, written in Ruby; `#{File.dirname(__FILE__)}` is the `.mdlrc`'s directory.
_MDL_STYLE = re.compile(r"""^\s*style\s+["'](?:#\{File\.dirname\(__FILE__\)\}/)?([^"'#{}]+)["']""", re.MULTILINE)


def _settings(project: Project) -> frozenset[str]:
    """Settings files written in a language's syntax that a tool's config names: the root `.mdlrc`'s rules file."""
    styles = _MDL_STYLE.findall(project.read_text(".mdlrc")) if project.exists(".mdlrc") else []
    return frozenset(posixpath.normpath(style.removeprefix("./")) for style in styles)


def _own_code(project: Project) -> tuple[tuple[str, str], ...]:
    """Each ecosystem's own code (see `Ecosystem.own_code`), as (path, the ecosystem's label)."""
    return tuple(
        sorted(
            (path, ecosystem.label)
            for ecosystem in registered()
            if ecosystem.own_code is not None
            for path in ecosystem.own_code(project)
        )
    )


def _unread_own_code(project: Project) -> Iterator[UnreadOwnCode]:
    """Each ecosystem's configurations of its own code that do not parse (see `Ecosystem.own_code_unread`)."""
    for ecosystem in registered():
        for path, reason in ecosystem.own_code_unread(project) if ecosystem.own_code_unread is not None else ():
            yield UnreadOwnCode(origin=Origin(path=path), ecosystem=ecosystem.label, reason=reason)


def _generated(project: Project) -> frozenset[str]:
    """The directories an ecosystem's own build generates and builds (see `Ecosystem.generated_directories`)."""
    return frozenset(
        directory
        for ecosystem in registered()
        if ecosystem.generated_directories is not None
        for directory in ecosystem.generated_directories(project)
    )


def _environments(project: Project, sources: list[SourceFile]) -> frozenset[str]:
    """Developer-environment files (see `Ecosystem.environment_files`), unless their language is the only one."""
    found = {
        (path, language)
        for ecosystem in registered()
        if ecosystem.environment_files is not None
        for path in ecosystem.environment_files(project)
        for language in ecosystem.languages
    }
    paths = {path for path, _ in found}
    languages = {language for _, language in found}
    others = {
        source.language
        for source in sources
        if source.language and not source.vendored and source.path not in paths and source.language not in languages
    }
    return frozenset(paths) if others else frozenset()


def _test_units(project: Project) -> frozenset[str]:
    """The units an ecosystem's build files mark as test units (see `Ecosystem.test_units`)."""
    return frozenset(
        directory
        for ecosystem in registered()
        if ecosystem.test_units is not None
        for directory in ecosystem.test_units(project)
    )


def _with_code_elsewhere(project: Project, facts: Facts, units: tuple[Unit, ...]) -> Iterator[Fact]:
    """The `units`, plus a `CodeElsewhere` for each that takes all its code from elsewhere."""
    yield from units
    directories, known = tuple(unit.directory for unit in units), formats()
    holding = {
        owner(source.path, directories)
        for source in facts.of(SourceFile)
        if source.language is not None and source.language not in known and not source.vendored
    }
    for ecosystem in registered():
        found = ecosystem.code_elsewhere(project) if ecosystem.code_elsewhere is not None else {}
        for directory, taken in found.items():
            if directory in directories and directory not in holding:
                yield CodeElsewhere(origin=Origin(path=directory), taken_from=taken)


def _outside(paths: Iterable[str], directories: frozenset[str]) -> list[str]:
    return [path for path in paths if not any(within(path, directory) for directory in directories)]


def _sources(project: Project, generated: frozenset[str]) -> Iterator[SourceFile]:
    """The project's sources (formats also in configuration directories), minus editor and tool settings and
    `generated` code."""
    known, settings = _source_suffixes(), _settings(project)
    vendored = frozenset(project.vendored_files(hidden=PRODUCT_HIDDEN))
    for path in _outside((*project.files(hidden=PRODUCT_HIDDEN), *sorted(vendored)), generated):
        if PurePosixPath(path).name in _EDITOR_SETTINGS or path in settings:
            continue
        found = known.get(PurePosixPath(path).suffix)
        if found is None and (named := _by_name(path)) is not None:
            found = named[1:]
        if found is not None and not _binary(project, path, found[0]):
            # What the repository file names vendored is vendored code, wherever it is (docs/rules.md section 3).
            purpose, lines = ("vendored", 0) if path in vendored else _role_and_lines(project, path, found[0])
            yield SourceFile(
                origin=Origin(path=path), language=found[0], role=purpose, lines=lines, **_head(project, path, lines)
            )


def _binary(project: Project, path: str, language: str | None) -> bool:
    """Whether a text-language file has a NUL in its first kilobyte (a `.mts` video; upstream #483).

    UTF-16 files (their byte order mark reads as two replacement characters) are text."""
    if language is None or any(language in ecosystem.unlined for ecosystem in registered()):
        return False
    head = project.read_head(path, 1024)
    return "\x00" in head and not head.startswith("\ufffd\ufffd")


def _role_and_lines(project: Project, path: str, language: str | None) -> tuple[str, int]:
    """A source's role and line count (0 for vendored code and line-less formats)."""
    purpose = role(path)
    unlined = any(language in ecosystem.unlined for ecosystem in registered())
    return purpose, 0 if purpose == "vendored" or unlined else _lines(project, path)


# Headers outside generators write atop their output. Go's `Code generated by X. DO NOT EDIT.` names X; an X that
# is a path is the project's own generator.
_GENERATED = (
    ("protoc", re.compile(r"generated by the protocol buffer compiler|Code generated by protoc-gen-\w+", re.I)),
    ("gRPC", re.compile(r"generated by the gRPC", re.I)),
    ("SWIG", re.compile(r"generated by SWIG", re.I)),
    ("bison", re.compile(r"made by GNU Bison|generated by bison", re.I)),
    ("flex", re.compile(r"generated by flex|A lexical scanner generated by flex", re.I)),
    ("re2c", re.compile(r"generated by re2c", re.I)),
    ("moc", re.compile(r"Meta object code from reading C\+\+ file", re.I)),
    ("Qt uic", re.compile(r"Created by: Qt User Interface Compiler", re.I)),
    ("Cython", re.compile(r"Generated by Cython", re.I)),
    ("Thrift", re.compile(r"Autogenerated by Thrift Compiler", re.I)),
    ("FlatBuffers", re.compile(r"automatically generated by the FlatBuffers compiler", re.I)),
    ("Cap'n Proto", re.compile(r"Generated by Cap'n Proto compiler", re.I)),
    ("gperf", re.compile(r"ANSI-C code produced by gperf", re.I)),
)


class _Head(TypedDict):
    generator: str
    license: str


def _head(project: Project, path: str, lines: int) -> _Head:
    """The outside generator and SPDX license a source's first lines name ("" when absent)."""
    if not lines:
        return {"generator": "", "license": ""}
    head = project.read_head(path, 1024)
    spdx = SPDX_IDENTIFIER.search(head)
    return {
        "generator": next((name for name, pattern in _GENERATED if pattern.search(head)), ""),
        "license": spdx[1] if spdx else "",
    }


def _lines(project: Project, path: str) -> int:
    """A file's line count, including a last line without a newline."""
    data = project.read_bytes(path)
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _located(ecosystem: Ecosystem, found: Iterable[tuple[str, str]]) -> Iterator[ContentLanguages]:
    """What a probe found, grouped by directory."""
    directories: dict[str, set[str]] = {}
    for path, language in found:
        directories.setdefault(directory_of(path), set()).add(language)
    for directory, names in sorted(directories.items()):
        yield ContentLanguages(origin=Origin(path=directory), ecosystem=ecosystem.label, languages=frozenset(names))


def _content(project: Project) -> tuple[list[ContentLanguages], set[str]]:
    """What each ecosystem's probe finds (by directory, or for the whole project), and the files it found."""
    content: list[ContentLanguages] = []
    paths: set[str] = set()
    for ecosystem in registered():
        if ecosystem.locate is not None:
            found = [(path, name) for path, name in ecosystem.locate(project) if name in ecosystem.languages]
            paths.update(path for path, _ in found)
            content.extend(_located(ecosystem, found))
        elif ecosystem.detect is not None and (languages := ecosystem.detect(project) & ecosystem.languages):
            content.append(ContentLanguages(origin=Origin(path="."), ecosystem=ecosystem.label, languages=languages))
    return content, paths


def _version(path: PurePosixPath, suffix: str) -> bool:
    """Whether `suffix` ends a version in the file name (pyenv's `3.12.0`), not a file type.

    True if all digits, or starting with a digit after a stem ending in one (`words.4th` is a file type)."""
    return suffix[1:].isdigit() or (suffix[1:2].isdigit() and path.stem[-1:].isdigit())


def _unrecognised(files: list[str], accounted: set[str], recognised: set[str]) -> Iterator[UnrecognisedSuffix]:
    """Suffixes of source-like files no ecosystem accounts for, most common first."""
    counts = Counter(
        suffix
        for path in files
        if path not in accounted
        and (suffix := PurePosixPath(path).suffix)
        and suffix not in recognised
        and not _version(PurePosixPath(path), suffix)
        and suffix.lower() not in NOT_SOURCE_SUFFIXES
        and not suffix.endswith("~")
        and _SERVICE_PROVIDERS not in path
    )
    for suffix, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        yield UnrecognisedSuffix(origin=Origin(path="."), suffix=suffix, files=count)


def _directory(build: BuildFile) -> str:
    """The directory a build file (or build directory) is in."""
    return directory_of(build.origin.path.rstrip("/"))


def _members(project: Project, build: BuildFile) -> list[str]:
    """The workspace member directories a build file declares, relative to the project."""
    system = next((found for found in build_systems() if found.name == build.build_system), None)
    if system is None or system.members is None or build.origin.path.endswith("/"):
        return []
    base = _directory(build)
    patterns = [
        str(PurePosixPath(base, pattern.removeprefix("./")))
        for pattern in system.members(project.read_text(build.origin.path))
    ]
    return [pattern.removeprefix("./") for pattern in patterns]


def _standalone(project: Project, builds: list[BuildFile]) -> set[str]:
    """Directories of `builds` whose build file is a standalone project (see `BuildSystem.standalone`), except
    test fixtures."""
    system = next((found for found in build_systems() if found.name == builds[0].build_system), None)
    if system is None or system.standalone is None:
        return set()
    files = (build for build in builds if not build.origin.path.endswith("/") and not fixture_data(build.origin.path))
    return {_directory(build) for build in files if system.standalone(project.read_text(build.origin.path))}


def _workspace_members(project: Project, builds: list[BuildFile], workspaces: set[str]) -> list[str]:
    """The workspace members `builds` declare; adds the declaring directories to `workspaces`."""
    members: list[str] = []
    for build in builds:
        if declared := _members(project, build):
            workspaces.add(_directory(build))
            members += declared
    return members


def _unit_roots(project: Project, builds: tuple[BuildFile, ...]) -> tuple[dict[str, list[str]], set[str]]:
    """Unit directory -> build systems, and the directories of workspace-declaring build files.

    Units are each build system's outermost directories, workspace members and standalone projects (upstream #188).
    Test data makes none: it is not judged (#714)."""
    builds = tuple(build for build in builds if not fixture_data(build.origin.path))
    roots: dict[str, list[str]] = {}
    workspaces: set[str] = set()
    deferring = {system.name for system in build_systems() if system.deferring}
    every = set(map(_directory, builds))
    for system in dict.fromkeys(build.build_system for build in builds):
        own = [build for build in builds if build.build_system == system]
        directories = set(map(_directory, own))
        # A deferring build system's file below any build file is part of that file's unit.
        above = every if system in deferring else directories
        members = _workspace_members(project, own, workspaces)
        standalone = _standalone(project, own)
        for directory in sorted(directories):
            if directory in standalone or _root(directory, members, above):
                roots.setdefault(directory, []).append(system)
    return roots, workspaces


def _root(directory: str, members: Iterable[str], above: set[str]) -> bool:
    """Whether a build file's `directory` is a unit's: a workspace member, or below no other build file `above`."""
    if any(fnmatchcase(directory, pattern) for pattern in members):
        return True
    return not any(other != directory and within(directory, other) for other in above)


def _languages_by_purpose(facts: Facts) -> tuple[set[str], set[str]]:
    """The languages and formats of own sources in product code, and in auxiliary code."""
    product: set[str] = set()
    auxiliary: set[str] = set()
    for source in facts.of(SourceFile):
        if source.language is not None and not source.vendored:
            (auxiliary if source.role in AUXILIARY_UNITS else product).add(source.language)
    return product, auxiliary


def _auxiliary_languages(facts: Facts) -> frozenset[str]:
    """Languages and formats found only in auxiliary code (upstream #182), such as a C test fixture.

    Excluded: languages a non-auxiliary build file builds, or of an ecosystem the product uses (Kotlin tests in a
    Java project). Empty when no product would be left; plain format files (CI YAML) are no product."""
    product, auxiliary = _languages_by_purpose(facts)
    product |= _built(facts, product)
    product |= set(_content_names(facts))
    product |= {
        language for ecosystem in registered() if ecosystem.languages & product for language in ecosystem.languages
    }
    return frozenset(auxiliary - product) if product - _plain_formats(facts) else frozenset()


def _built(facts: Facts, sources: set[str]) -> set[str]:
    """The languages non-auxiliary build files declare (see `given_way`)."""
    built = (build for build in facts.of(BuildFile) if role(_directory(build), directory=True) not in AUXILIARY_UNITS)
    return given_way((language for build in built for language in build.languages), sources)


def _plain_formats(facts: Facts) -> set[str]:
    """Formats that are no product on their own: all but those a content probe found (a Helm chart)."""
    return set(formats()) - set(_content_names(facts))


def _own(languages: Iterable[str], path: str, named: Selectors, *, directory: bool = False) -> set[str]:
    """The `languages` that `--auxiliary` does not name for `path`."""
    return {language for language in languages if not named.matching(path, language, directory=directory)}


type _ByUnit = dict[str, set[str]]


def _sources_by_unit(facts: Facts, roots: Iterable[str], named: Selectors) -> tuple[_ByUnit, _ByUnit]:
    """Unit -> languages and unit -> formats of its sources. Vendored and `--auxiliary` code add none."""
    known, roots = formats(), tuple(roots)
    languages: _ByUnit = {".": set(), **{root: set() for root in roots}}
    formats_: _ByUnit = {}
    for source in facts.of(SourceFile):
        if source.language is not None and not source.vendored:
            found = formats_ if source.language in known else languages
            found.setdefault(owner(source.path, roots), set()).update(_own([source.language], source.path, named))
    return languages, formats_


def _failsafe(project: Project, facts: Facts, named: Selectors) -> Selectors:
    """`named`, with the failsafe applied to the units (docs/rules.md section 3). Tests, vendored code and what an
    outside generator or a package manager wrote are not counted."""
    roots, _ = _unit_roots(project, facts.of(BuildFile))
    sources = (
        (source.path, source.language, _size(project, source))
        for source in facts.of(SourceFile)
        if source.role not in ("test", "vendored")
        and not source.generator
        and posixpath.basename(source.path) not in TOOL_WRITTEN
    )
    return named.failsafe(sources, tuple(roots))  # none: `owner` gives the root


def _size(project: Project, source: SourceFile) -> int:
    """What the failsafe counts of a file: a data file is one; code is its lines, or those that are code."""
    if measured_as(source.language) == "data":
        return 1  # pragma: no mutate (data is measured against data alone: any count per file gives the same shares)
    counting = [found.code_lines for found in registered() if source.language in found.languages and found.code_lines]
    return counting[0](project.read_bytes(source.path)) if counting else source.lines


def _units(project: Project, facts: Facts, named: Selectors) -> Iterator[Unit]:
    roots, workspaces = _unit_roots(project, facts.of(BuildFile))
    languages, formats_ = _sources_by_unit(facts, roots, named)
    # A build file's languages count for its unit, unless it only declares a workspace.
    for build in facts.of(BuildFile):
        if (directory := _directory(build)) not in workspaces or languages.get(directory):
            unit = languages.setdefault(owner(directory, roots), set())
            unit.update(given_way(_own(build.languages, build.origin.path, named), unit))
    known = formats()
    for content in facts.of(ContentLanguages):
        names = _own(content.languages, content.origin.path, named, directory=True)
        holder = owner(content.origin.path, roots)
        languages.setdefault(holder, set()).update(names - known)
        formats_.setdefault(holder, set()).update(names & known)
    tests = _test_units(project)
    for directory in sorted(languages, key=lambda root: (root != ".", root)):
        if (purpose := role(directory, directory=True)) == "vendored":
            continue
        purpose = "test" if directory in tests else purpose
        yield Unit(
            role=purpose,
            origin=Origin(path=directory),
            build_systems=tuple(roots.get(directory, ())),
            languages=frozenset(languages[directory]),
            formats=frozenset(formats_.get(directory, ())),
            tests=_tested(project, facts, directory, tuple(languages)) if purpose == "test" else (),
        )


def _tested(project: Project, facts: Facts, directory: str, units: tuple[str, ...]) -> tuple[str, ...]:
    """The units a test unit tests: its path dependencies and its enclosing non-root unit; empty means all."""
    others = tuple(unit for unit in units if unit != directory)
    found = [owner(path, others) for path in _path_dependencies(project, facts, directory)]
    # The root's folder is its own: no unit encloses it.
    if (parent := owner(directory_of(directory), others)) != ".":
        found.append(parent)
    return tuple(dict.fromkeys(unit for unit in found if unit != directory))


def _path_dependencies(project: Project, facts: Facts, directory: str) -> Iterator[str]:
    """Project paths of the path dependencies of the build files at `directory`."""
    systems = {system.name: system for system in build_systems()}
    for build in facts.of(BuildFile):
        system = systems.get(build.build_system)
        if _directory(build) != directory or system is None or system.path_dependencies is None:
            continue
        for path in system.path_dependencies(project.read_text(build.origin.path)):
            yield posixpath.normpath(posixpath.join(directory, path))


def ci_test_units(project: Project, facts: Facts) -> Facts:
    """`facts`, with product units an ecosystem's CI shows to be test units marked so (see
    `Ecosystem.ci_test_units`)."""
    tests = {
        directory: tested
        for ecosystem in registered()
        if ecosystem.ci_test_units is not None
        for directory, tested in ecosystem.ci_test_units(project, facts).items()
    }
    units = tuple(unit.directory for unit in facts.of(Unit))
    return Facts(
        replace(fact, role="test", tests=tests[fact.directory] or _tested(project, facts, fact.directory, units))
        if isinstance(fact, Unit) and fact.role == "product" and fact.directory in tests
        else fact
        for fact in facts
    )


def tests_unit(facts: Facts) -> Callable[[str, str], bool]:
    """Whether a path is in a test unit that tests a given unit (see `Unit.tests`)."""
    units = {found.directory: found for found in facts.of(Unit)}

    def tests(path: str, unit: str) -> bool:
        found = units.get(owner(path, units))
        return found is not None and found.role == "test" and (not found.tests or unit in found.tests)

    return tests


type _Found = list[tuple[BuildFile | None, str]]


def _builds_and_sources(
    project: Project, files: list[str], generated: frozenset[str]
) -> tuple[_Found, list[SourceFile]]:
    """The build files and sources among `files`; developer-environment files count as neither."""
    sources = list(_tool_configuration(list(_sources(project, generated))))
    environments = _environments(project, sources)
    found = [(build, path) for build, path in _build_files(project, files) if path not in environments]
    return found, [replace(source, language=None) if source.path in environments else source for source in sources]


def structure_facts(project: Project) -> Iterator[Fact]:
    """All structure facts: build files, sources, content, ambiguous sources, unrecognised suffixes, units."""
    generated = _generated(project)
    files = _outside(project.files(), generated)
    found, found_sources = _builds_and_sources(project, files, generated)
    content, located = _content(project)
    plain = Facts((*(fact for fact, _ in found if fact is not None), *found_sources, *content))
    yield from plain
    names = project_languages(plain) | project_formats(plain)
    confirmed = [ecosystem for ecosystem in registered() if ecosystem.languages & names]
    declared = frozenset(language for build in plain.of(BuildFile) for language in build.languages)
    ambiguous = list(_ambiguous(project, files, confirmed, plain.of(SourceFile), declared))
    yield from ambiguous
    sources = (*plain.of(SourceFile), *ambiguous)
    recognised = {signal for source in sources if (signal := source_signal(source.path)).startswith(".")}
    recognised |= {suffix for name in names for suffix in BUILT_LANGUAGE_SUFFIXES.get(name, ())}
    accounted = {*(path for _, path in found), *(source.path for source in sources), *located}
    yield from _unrecognised(files, accounted, recognised)
    yield from _role_facts(project, Facts((*plain, *ambiguous)))


def _role_facts(project: Project, every: Facts) -> Iterator[Fact]:
    """The project's own and auxiliary code, what of it was not read, and its units (docs/rules.md section 3)."""
    # A language only in tests is auxiliary; none for being in a few files (#182).
    implied = _auxiliary_languages(every)
    listed = tuple(project.named.auxiliary)
    own = _own_code(project)
    named = Selectors.parse(project.auxiliary, implied, project.primary, listed, own)
    yield _auxiliary_code(project, implied, own)
    yield from _unread_own_code(project)
    if (code := _named_code(project)).scope():
        yield code
    named = _failsafe(project, every, named)
    yield from named.product_units.values()
    yield from _with_code_elsewhere(project, every, tuple(_units(project, every, named)))


def _auxiliary_code(project: Project, implied: Iterable[str], own: tuple[tuple[str, str], ...]) -> AuxiliaryCode:
    """What makes code auxiliary: the names given, the languages implied, `--primary` and ecosystems' own code."""
    return AuxiliaryCode(
        origin=Origin(path="."),
        named=tuple(project.auxiliary),
        implied=tuple(sorted(implied)),
        primary=tuple(project.primary),
        own=own,
    )


def _named_code(project: Project) -> NamedCode:
    """The code the repository file and the options name."""
    return NamedCode(
        origin=Origin(path="."),
        auxiliary=tuple(project.named.auxiliary.items()),
        test_data=tuple(project.named.test_data.items()),
        vendored=tuple(project.named.vendored.items()),
        given=(
            ("--auxiliary", project.auxiliary),
            ("--primary", project.primary),
            ("--exclude", tuple(sorted(map(str, project.excluded)))),
        ),
    )


def host_built(facts: Facts) -> dict[tuple[str, str], str]:
    """(unit, language) -> the non-C build systems that compile a unit's C or C++ code (upstream #186).

    Examples: an R package's src/, cgo. A unit with no build system (header-only) is not included."""
    builders = {
        system.name
        for ecosystem in registered()
        if ecosystem.languages & C_FAMILY
        for system in ecosystem.build_systems
    }
    return {
        (unit.directory, language): ", ".join(unit.build_systems)
        for unit in facts.of(Unit)
        if unit.build_systems and not builders & set(unit.build_systems)
        for language in sorted(unit.languages & C_FAMILY)
    }


__all__ = [
    "CONFIGURATION_DIRECTORIES",
    "NOT_SOURCE_SUFFIXES",
    "BuildFile",
    "CodeElsewhere",
    "ContentLanguages",
    "SourceFile",
    "Unit",
    "UnrecognisedSuffix",
    "ci_test_units",
    "host_built",
    "project_formats",
    "project_languages",
    "source_languages",
    "source_signal",
    "structure_facts",
    "tests_unit",
]
