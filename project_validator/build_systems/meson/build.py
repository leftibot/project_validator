"""Meson: its build files, declared languages, build types, and `meson test`."""

from __future__ import annotations

from project_validator.build_systems.cmake.build import in_cmake_build_tree, target_run
from project_validator.build_systems.meson import declared_languages
from project_validator.build_systems.meson.evaluation import LANGUAGES
from project_validator.build_systems.model import BuildSystem
from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.arguments import option_values
from project_validator.facts.dependencies import Lock, PackageManager, manifest_reader
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run, all_of, any_of, starts, with_option

BUILD_FILE = "meson.build"

# Meson language name -> language, for project() declarations.
MESON_LANGUAGES = {"c": "C", "cpp": "C++", "fortran": "Fortran", "rust": "Rust"}
# The languages Meson compiles that have no build system of their own.
COMPILED = frozenset(LANGUAGES.values())


def meson_declared_languages(_path: str, text: str) -> frozenset[str]:
    """The languages a meson.build's `project()` declares."""
    return frozenset(MESON_LANGUAGES[name] for name in declared_languages(text) if name in MESON_LANGUAGES)


# --- tests


# `meson test`, or ninja's `test` target in a build directory that CMake does not configure (upstream #798).
_any_test = any_of(starts(("meson", "test")), all_of(starts(("ninja",)), with_option("test")))


def _meson_test(command: Command, facts: Facts) -> Run | None:
    run = target_run(command)
    if run is not None and in_cmake_build_tree(command, facts, run[0]):
        return None
    return tested() if _any_test(command) else None


MESON_TESTS = test_runner(
    name="meson test",
    # Rust has Cargo's runner.
    languages=COMPILED,
    how="meson test",
    runs=_meson_test,
    tests=Definition(
        found=lambda facts: (found.path for found in facts.where(Setting, tool="Meson", key="test")),
        default=False,
        from_test_units=True,
        describe=f"tests registered with Meson's test() in {BUILD_FILE}",
    ),
    reads=("Meson",),
)

# Meson build type -> kind of build; `plain` and `custom` say nothing about optimisation.
_MESON_BUILD_TYPES = {"debug": "debug", "debugoptimized": "release", "release": "release", "minsize": "release"}


def meson_build_types(command: Command) -> frozenset[str]:
    """The build type `meson setup`/`configure` chooses with `--buildtype` or `-Dbuildtype`; setup defaults to debug."""
    argv = resolved(command)
    if argv[:1] != ("meson",) or len(argv) < 2 or argv[1] not in ("setup", "configure"):
        return frozenset()
    chosen = [
        *option_values(argv, "--buildtype"),
        *(word.split("=", 1)[1] for word in argv if word.startswith("-Dbuildtype=")),
    ]
    chosen += [value.split("=", 1)[1] for value in option_values(argv, "-D") if value.startswith("buildtype=")]
    if not chosen and argv[1] == "setup":
        chosen = ["debug"]
    return frozenset(_MESON_BUILD_TYPES[value] for value in chosen if value in _MESON_BUILD_TYPES)


MESON = BuildSystem(
    name="Meson",
    files=(BUILD_FILE, "meson.options"),
    declared_languages=meson_declared_languages,
    build_types=meson_build_types,
)


# Meson's own dependency manager: wraps have no lockfile, and are suggested to projects declaring no dependencies.
MESON_WRAPS = manifest_reader(
    name="Meson wraps", manager="Meson wraps", files=("subprojects/*.wrap",), declares=lambda _path, _text: True
)
MESON_WRAPS_MANAGER = PackageManager(name="Meson wraps", languages=COMPILED, lock=Lock.NEVER, suggested=True)
