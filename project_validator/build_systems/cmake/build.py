"""CMake: its build files, build trees, and the build types its commands build."""

from __future__ import annotations

import posixpath
from collections.abc import Callable
from itertools import takewhile
from pathlib import Path

from project_validator.build_configurations import build_type_kinds
from project_validator.build_systems.cmake.conditions import LANGUAGE_NAMES
from project_validator.build_systems.cmake.syntax import CMakeSyntaxError, Invocation, Kind, invocations
from project_validator.build_systems.make import make_goals
from project_validator.build_systems.model import C_AND_CXX, BuildSystem
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import has_option, option_values, positional, program
from project_validator.facts.dependencies import Lock, PackageManager
from project_validator.facts.tools import build_trees


def cmake_build_types(command: Command) -> frozenset[str]:
    """The build types a cmake or ctest command builds or tests: `-DCMAKE_BUILD_TYPE=` (or the environment variable)
    when configuring, `--config` when building or installing, `-C` when testing."""
    argv = resolved(command)
    name = program(argv)
    if name == "ctest":
        return build_type_kinds(*option_values(argv, "-C", "--build-config"))
    if name != "cmake":
        return frozenset()
    defined = definitions(argv).get("CMAKE_BUILD_TYPE")
    if defined is None and cmake_configures(argv):
        defined = command.env.get("CMAKE_BUILD_TYPE")
    return build_type_kinds(*([] if defined is None else [defined]), *option_values(argv, "--config"))


def definitions(argv: tuple[str, ...]) -> dict[str, str]:
    """The variables a cmake command defines with `-D`, by name."""
    found: dict[str, str] = {}
    words = iter(argv[1:])
    for word in words:
        if word.startswith("-D"):
            name, _, value = (word[2:] or next(words, "")).partition("=")
            found[name.partition(":")[0]] = value
    return found


def cmake_compiler_evidence(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The words of a cmake command that show its compiler: the generator (MinGW Makefiles means gcc), unless a
    compiler variable (`-DCMAKE_CXX_COMPILER=icx`) or toolset (`-T ClangCL`) names one."""
    names = any(name.endswith("_COMPILER") for name in definitions(argv)) or option_values(argv, "-T", "--toolset")
    if program(argv) != "cmake" or not names:
        return argv
    shown: list[str] = []
    words = iter(argv)
    for word in words:
        if word == "-G":
            next(words, None)  # `-G "MinGW Makefiles"`
        elif not word.startswith("-G"):  # `-GNinja`
            shown.append(word)
    return tuple(shown)


def built_targets(argv: tuple[str, ...]) -> list[str]:
    """The targets `cmake --build` builds: those after `--target` (or `-t`), else every `ALL` target."""
    targets = [
        name
        for at, word in enumerate(argv)
        if word in ("--target", "-t")
        for name in takewhile(lambda name: not name.startswith("-"), argv[at + 1 :])
    ]
    return targets or ["all"]


def cmake_configures(argv: tuple[str, ...]) -> bool:
    """Whether a cmake command configures a build tree, and so reads the CMake files."""
    excluded = ("--build", "--install", "-E", "-P", "--open", "--help", "--version")
    return program(argv) == "cmake" and not has_option(argv, *excluded)


def unread_preset(argv: tuple[str, ...]) -> str | None:
    """The configure preset a cmake configure may take its build type from, when it gives none itself: presets are
    not read, so its build type is not known (docs/rules.md, G2, #767)."""
    if not cmake_configures(argv) or "CMAKE_BUILD_TYPE" in definitions(argv):
        return None
    return next(iter(option_values(argv, "--preset")), None)


# The options of a cmake configure whose value may be the next word.
_WITH_VALUE = frozenset(
    {"-A", "-B", "-C", "-D", "-G", "-S", "-T", "-U", "--install-prefix", "--log-level", "--preset", "--toolchain"}
)


def configured_directories(command: Command) -> frozenset[str]:
    """The source directories a cmake configure command may configure, from the project's root: those `-S` names,
    else its positional words (one may be an option's value), else the directory it runs in."""
    argv = resolved(command)
    words, _options = positional(argv, _WITH_VALUE)
    sources = option_values(argv, "-S") or words or ["."]
    return frozenset(posixpath.normpath(posixpath.join(command.directory or ".", source)) for source in sources)


def _build_trees(facts: Facts) -> frozenset[tuple[str | None, str]]:
    """The (job, build tree) of each cmake configure (see `build_trees`)."""
    configures = (command for command in facts.of(Command) if cmake_configures(resolved(command)))
    return frozenset((command.job, tree) for command in configures for tree in build_trees(command))


def target_run(command: Command) -> tuple[str, frozenset[str]] | None:
    """Where `make` or `ninja` builds and the targets it names (`make -C build test`, `ninja test`); None for other
    commands."""
    if (made := make_goals(command)) is not None:
        return made[0], frozenset(made[1])
    argv = resolved(command)
    if program(argv) != "ninja":
        return None
    words, options = positional(argv, _NINJA_OPTIONS)
    return posixpath.normpath(posixpath.join(command.directory or ".", options.get("-C", "."))), frozenset(words)


def in_cmake_build_tree(command: Command, facts: Facts, directory: str) -> bool:
    """Whether `directory` is a build tree that `command`'s job configures with CMake (upstream #798)."""
    return (command.job, directory) in facts.once(_build_trees)


# ninja's options taking a value.
_NINJA_OPTIONS = frozenset({"-C", "-f", "-j", "-k", "-l", "-d", "-t", "-w"})


def is_cmake_build_tree(directory: Path) -> bool:
    return (directory / "CMakeCache.txt").is_file()


# project() keywords taking a value; languages follow the name or LANGUAGES.
_PROJECT_KEYWORDS = frozenset({"VERSION", "DESCRIPTION", "HOMEPAGE_URL", "COMPAT_VERSION", "SPDX_LICENSE"})


def _project_languages(invocation: Invocation) -> frozenset[str] | None:
    """The languages a project() call enables (C and C++ by default, nothing for NONE); None if one is a variable."""
    words = [argument.text for argument in invocation.arguments[1:] if argument.kind is not Kind.BRACKET]
    if any("${" in word for word in words):
        return None
    listed: list[str] = []
    listing, skip = True, False
    for word in words:
        if skip:
            skip = False
        elif word in _PROJECT_KEYWORDS:
            listing, skip = False, True
        elif word == "LANGUAGES":
            listing = True
        elif listing:
            listed.append(word)
    if not listed:
        return C_AND_CXX
    return frozenset(LANGUAGE_NAMES[word] for word in listed if word in LANGUAGE_NAMES)


def _enabled(invocation: Invocation) -> frozenset[str] | None:
    if invocation.name == "project":
        return _project_languages(invocation)
    words = [argument.text for argument in invocation.arguments]
    if any("${" in word for word in words):
        return None
    return frozenset(LANGUAGE_NAMES[word] for word in words if word in LANGUAGE_NAMES)


def cmake_declared_languages(path: str, text: str) -> frozenset[str]:
    """The languages a CMake file enables with project() and enable_language().

    A top-level file without project() gets CMake's implicit one (C and C++). A file that does not parse, or names a
    language with a variable, counts as C and C++.
    """
    try:
        calls = [call for call in invocations(text) if call.name in ("project", "enable_language")]
    except CMakeSyntaxError:
        return C_AND_CXX
    languages: set[str] = set()
    for call in calls:
        languages |= C_AND_CXX if (enabled := _enabled(call)) is None else enabled
    if path == "CMakeLists.txt" and not any(call.name == "project" for call in calls):
        languages |= C_AND_CXX
    return frozenset(languages)


def _preset_build_types(command: Command, read: Callable[[str], str | None]) -> frozenset[str]:
    """A `cmake --preset` configure's build type, from the presets files (`presets.preset_build_types`)."""
    from project_validator.build_systems.cmake.presets import preset_build_types  # presets reads configures

    return preset_build_types(command, read)


CMAKE = BuildSystem(
    name="CMake",
    files=("CMakeLists.txt",),
    declared_languages=cmake_declared_languages,
    is_build_tree=is_cmake_build_tree,
    build_types=cmake_build_types,
    configured_build_types=_preset_build_types,
    compiler_evidence=cmake_compiler_evidence,
)


# CMake's own dependency managers: no lockfile; suggested to projects declaring no dependencies.
CMAKE_PACKAGE_MANAGERS = tuple(
    PackageManager(name=name, languages=frozenset(LANGUAGE_NAMES.values()), lock=Lock.NEVER, suggested=True)
    for name in ("CPM", "FetchContent")
)
