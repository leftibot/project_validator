"""The build system model: its files, languages, build trees, build types and workspace members.

Each is defined once (shared ones here, the rest in their one language's profile) and named by the ecosystems that use
it."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from emptyproof.core import Project
from emptyproof.facts import Command
from emptyproof.facts.roles import role

# C and C++, which CMake enables by default; with Objective-C and Objective-C++, judged by the C and C++ pages
# (docs/rules.md section 4), the C family.
C_AND_CXX = frozenset({"C", "C++"})
OBJECTIVE_C = frozenset({"Objective-C", "Objective-C++"})
C_FAMILY = C_AND_CXX | OBJECTIVE_C


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildSystem:
    """A build system recognised by its build files, in any directory.

    - `files`: file names (`CMakeLists.txt`), globs (`*.csproj`), or globs ending in `/` for a directory
      (`*.xcodeproj/`), recognised by the files inside it.
    - `languages`, plus `declared_languages(path, text)` read from a build file.
    - `is_build_tree`: the directory holds build output and is never inspected.
    - `build_types`: the build types (`debug`, `release`) a command builds; `configured_build_types`: those its build
      files decide.
    - `members`: workspace member directories (globs relative to the build file); each is a unit of its own.
    - `compiler_evidence`: the words of a command that show its compiler.
    - `standalone(text)`: whether a nested build file is a project of its own (a nested Package.swift, a named
      package.json); None: nested build files belong to the one above (a CMake subdirectory, a Maven module).
    - `path_dependencies`: directories of packages depended on by path (Cargo's `path = "../x"`), which tell what a
      test unit tests.
    - `generates`: other build systems' files it writes (erlang.mk's `rebar.config`); artifacts, not build systems.
    - `recognised(path, text)`: whether a file matching `files` is really its build file (a makefile that compiles C);
      None: every such file is.
    - `deferring`: its build file below another build system's belongs to that unit (a makefile in a CMake project's
      tests/).
    - `sources`: suffixes of the code it builds; a build file with none in its directory or below builds nothing (a
      Hugo Module's go.mod), so it is not this build system's. Empty: any build file is.
    """

    name: str
    files: tuple[str, ...]
    languages: frozenset[str] = frozenset()
    declared_languages: Callable[[str, str], frozenset[str]] | None = None
    is_build_tree: Callable[[Path], bool] | None = None
    build_types: Callable[[Command], frozenset[str]] | None = None
    # Build types its build files decide (Cargo's custom profiles inheriting `release`), given a file reader (None: no
    # such file).
    configured_build_types: Callable[[Command, Callable[[str], str | None]], frozenset[str]] | None = None
    members: Callable[[str], tuple[str, ...]] | None = None
    compiler_evidence: Callable[[tuple[str, ...]], tuple[str, ...]] | None = None
    standalone: Callable[[str], bool] | None = None
    path_dependencies: Callable[[str], tuple[str, ...]] | None = None
    generates: tuple[str, ...] = ()
    recognised: Callable[[str, str], bool] | None = None
    deferring: bool = False
    sources: tuple[str, ...] = ()


def standalone_package(_text: str) -> bool:
    """`standalone` for build systems whose nested build files are always projects of their own (Mix)."""
    return True


def own_build_files(project: Project, patterns: Iterable[str]) -> dict[str, str]:
    """The project's own files (not vendored code's) that `patterns` name (`CMakeLists.txt`, `*.cmake`), with their
    text (#863)."""
    names = tuple(patterns)
    paths = (path for path in project.files() if role(path) != "vendored")
    return {path: project.read_text(path) for path in paths if any(PurePosixPath(path).match(name) for name in names)}


__all__ = ["C_AND_CXX", "C_FAMILY", "OBJECTIVE_C", "BuildSystem", "own_build_files", "standalone_package"]
