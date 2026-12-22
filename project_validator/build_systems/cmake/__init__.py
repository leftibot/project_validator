"""CMake, read without running it: the files are evaluated as configuring would (see `evaluation`) and presets are
read. The results become facts: compiler and linker options and build settings per build, CTest tests, and CPM and
FetchContent dependencies. `cmake --build` runs the commands of the custom targets it builds.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from project_validator.build_systems.cmake.build import CMAKE as CMAKE_BUILD_SYSTEM
from project_validator.build_systems.cmake.build import CMAKE_PACKAGE_MANAGERS, built_targets, definitions
from project_validator.build_systems.cmake.commands import Collector, CustomTarget
from project_validator.build_systems.cmake.ctest import CTEST, TEST_EXECUTABLES
from project_validator.build_systems.cmake.evaluation import Evaluation
from project_validator.build_systems.cmake.presets import PRESET_FILES, preset_facts
from project_validator.build_systems.cmake.run_cmake import RUN_CMAKE_ACTION
from project_validator.core import Context, Project
from project_validator.facts import Command, Fact, Origin, PartlyRead, Unknown, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.build import BuildTarget, CompilerOption
from project_validator.facts.expansion import CommandExpander, Expansion, Script, joined
from project_validator.facts.roles import role
from project_validator.facts.settings import SettingsReader
from project_validator.facts.shell import command_line

CMAKE_FILES = ("CMakeLists.txt", "*.cmake")
# A configure_file() template (e.g. `@PACKAGE_INIT@`): a substitution where a command must be. It is rendered before
# CMake reads it, so it is not one of the project's CMake files.
_TEMPLATE = re.compile(r"^[ \t]*@[A-Za-z_]\w*@", re.MULTILINE)


@dataclass(frozen=True, slots=True, kw_only=True)
class CMakeProject:
    """What a project's CMake files set (as facts), and the custom targets they define, by name."""

    facts: tuple[Fact, ...]
    targets: Mapping[str, tuple[CustomTarget, ...]]


def _evaluated(files: Mapping[str, str], source: Callable[[str], str | None] = lambda _path: None) -> CMakeProject:
    """What the CMake `files` set; `source` reads a test's source file, if it can (a CTest test whose sources' tests
    are all empty registers none: upstream #583)."""
    collector = Collector()
    evaluation = Evaluation(files=frozenset(files), read=files.__getitem__, observer=collector)
    evaluation.evaluate()
    collector.empty_registrations(source)
    targets = {
        name: tuple(
            CustomTarget(
                name=target.name,
                all=target.all,
                commands=target.commands,
                depends=(*target.depends, *collector.dependencies.get(name, ())),
                directory=target.directory,
            )
            for target in found
        )
        for name, found in collector.targets.items()
    }
    facts = (*collector.scoped(), *collector.test_executables(), *_read_in_part(evaluation))
    return CMakeProject(facts=tuple(dict.fromkeys(facts)), targets=targets)


def _read_in_part(evaluation: Evaluation) -> Iterator[Fact]:
    """What the evaluation could not follow: an unreadable file is unknown; one with too complex conditions is noted."""
    for path, problem in evaluation.problems.items():
        yield Unknown(
            origin=Origin(path=path, span=problem.span),
            subject=f"the CMake file {path}",
            reason=problem.reason,
            hides="settings",
            tools=("CMake",),
        )
    for path, note in evaluation.notes.items():
        yield PartlyRead(origin=Origin(path=path, span=note.span), subject=f"the CMake file {path}", reason=note.reason)


def _files(project: Project, patterns: Iterable[str]) -> dict[str, str]:
    """The project's own files (not vendored code's) that `patterns` name, with their text."""
    names = tuple(patterns)
    paths = (path for path in project.files() if role(path) != "vendored")
    return {path: project.read_text(path) for path in paths if any(PurePosixPath(path).match(name) for name in names)}


def cmake_project(context: Context) -> CMakeProject:
    """The evaluation of the project's CMake files, made once."""
    project = context.project

    def source(path: str) -> str | None:
        return project.read_text(path) if project.exists(path) else None

    return context.shared("CMake", lambda: _evaluated(_untemplated(_files(project, CMAKE_FILES)), source))


def _untemplated(files: Mapping[str, str]) -> dict[str, str]:
    return {path: text for path, text in files.items() if not _TEMPLATE.search(text)}


def _read_cmake(context: Context) -> Iterator[Fact]:
    """The CMake files' facts, then the presets'; a preset's flags reach every target that compiles."""
    facts = cmake_project(context).facts
    yield from facts
    targets = frozenset(fact.name for fact in facts if isinstance(fact, BuildTarget))
    for fact in preset_facts(_files(context.project, PRESET_FILES)):
        yield replace(fact, reaches=targets) if targets and isinstance(fact, CompilerOption) else fact


CMAKE = SettingsReader(name="CMake", files=(*CMAKE_FILES, *PRESET_FILES), read_project=_read_cmake)

# --- custom targets

_BUILT_BY_ALL = ("all", "ALL_BUILD")


def _scripts(project: CMakeProject, name: str, built: set[tuple[str, str]]) -> Iterator[Script]:
    """The commands building the custom target `name` runs, after those of the custom targets it depends on."""
    found = (
        [target for targets in project.targets.values() for target in targets if target.all]
        if name in _BUILT_BY_ALL
        else project.targets.get(name, ())
    )
    for target in found:
        if (target.name, target.directory) in built:
            continue
        built.add((target.name, target.directory))
        for dependency in target.depends:
            yield from _scripts(project, dependency, built)
        for argv, origin in target.commands:
            yield Script(
                text=command_line(argv), origin=origin, directory=None if target.directory == "." else target.directory
            )


def _custom_targets(command: Command, context: Context) -> list[Expansion] | None:
    """`cmake --build <dir> [--target <name>...]`: the commands of the custom targets it builds."""
    argv = resolved(command)
    if not starts_with(argv, ("cmake", "--build")):
        return None
    project = cmake_project(context)
    built: set[tuple[str, str]] = set()
    scripts: list[Expansion] = [script for name in built_targets(argv) for script in _scripts(project, name, built)]
    return scripts or None


CUSTOM_TARGETS = CommandExpander(name="CMake custom targets", expand=_custom_targets)

# --- scripts


def _script_arguments(argv: tuple[str, ...]) -> tuple[dict[str, str], str | None]:
    """`cmake [-D name[:type]=value]... -P script`: the variables it defines before the script, and the script (None:
    not `-P`)."""
    if "-P" not in argv[1:]:
        return definitions(argv), None
    at = argv.index("-P", 1)
    return definitions(argv[:at]), argv[at + 1] if at + 1 < len(argv) else None


def _scripts_run(command: Command, context: Context) -> list[Expansion] | None:
    """`cmake -P script`: the commands the script's `execute_process()` calls run."""
    argv = resolved(command)
    if argv[:1] != ("cmake",):
        return None
    defines, script = _script_arguments(argv)
    path = posixpath.normpath(joined(command.directory, script)) if script else None
    if path is None or not context.project.exists(path):
        return None
    files = _untemplated(_files(context.project, CMAKE_FILES))
    collector = Collector()
    evaluation = Evaluation(files=frozenset(files), read=files.__getitem__, observer=collector)
    evaluation.script(path, defines)
    # A script read in part hides commands: unknown, as an expansion carries no note (#852).
    problems: list[Expansion] = [
        Unknown(origin=Origin(path=at, span=problem.span), subject=f"the CMake script {at}", reason=problem.reason)
        for at, problem in (*evaluation.problems.items(), *evaluation.notes.items())
    ]
    return [
        *problems,
        *(Script(text=command_line(argv), origin=origin) for argv, origin in collector.processes),
    ] or None


SCRIPTS = CommandExpander(name="CMake scripts", expand=_scripts_run)

__all__ = [
    "CMAKE",
    "CMAKE_BUILD_SYSTEM",
    "CMAKE_FILES",
    "CMAKE_PACKAGE_MANAGERS",
    "CTEST",
    "CUSTOM_TARGETS",
    "PRESET_FILES",
    "RUN_CMAKE_ACTION",
    "SCRIPTS",
    "TEST_EXECUTABLES",
    "CMakeProject",
    "cmake_project",
]
