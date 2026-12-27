"""Zig (`zig build`): the Zig versions CI runs, the optimize modes it builds (ReleaseSafe keeps safety checks), and
its tools (`zig build test`, kcov, `zig fmt`, lizard). Zig has no warnings (they are errors), so no warning rule."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from project_validator.build_configurations import build_type_kinds
from project_validator.build_systems.model import standalone_package
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands, toolchain_patterns
from project_validator.facts import Command, Facts, Origin, Setting, resolved
from project_validator.facts.arguments import option_values, starts_with
from project_validator.facts.axes import versions_axis
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.fuzzing import FuzzTargets, fuzzed, fuzzer
from project_validator.facts.outputs import BuildOutput, directories, directory_output, ignored_at_top_level
from project_validator.facts.practices import (
    Practice,
    PracticeName,
    Wording,
    always,
    required,
    requirement_reader,
    without_program,
)
from project_validator.facts.roles import role
from project_validator.facts.settings import SettingsReader, settings
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by
from project_validator.text import pattern
from project_validator.tools.kcov import kcov_tool
from project_validator.tools.limits import function_length_limiters

ZIG = frozenset({"Zig"})
BUILD_FILE = "build.zig"
# Optimize mode -> build type.
_OPTIMIZE_MODES = {"Debug": "debug", "ReleaseSafe": "release", "ReleaseFast": "release", "ReleaseSmall": "release"}
_BUILDS = (("zig", "build"), ("zig", "test"))


def _zig_builds(argv: tuple[str, ...]) -> bool:
    return starts_with(argv, *_BUILDS) is not None


def zig_build_types(command: Command) -> frozenset[str]:
    """The build type of `zig build` (`-Doptimize=`) or `zig test` (`-O`); Debug by default."""
    argv = resolved(command)
    if not _zig_builds(argv):
        return frozenset()
    modes = option_values(argv, "-Doptimize", "-O")
    return build_type_kinds(*(_OPTIMIZE_MODES.get(mode, mode) for mode in modes or ["Debug"]))


def _is_build_tree(directory: Path) -> bool:
    return directory.name in (".zig-cache", "zig-cache", "zig-out") and (directory.parent / BUILD_FILE).is_file()


ZIG_BUILD = BuildSystem(
    name="Zig build",
    files=(BUILD_FILE, "build.zig.zon"),
    languages=ZIG,
    is_build_tree=_is_build_tree,
    build_types=zig_build_types,
    standalone=standalone_package,
)


# --- Tests and coverage ---------------------------------------------------------------------------------------------

ZIG_TEST_FILES = TestFiles(
    name="test blocks in .zig files",
    languages=ZIG,
    path=re.compile(r"\.zig$"),
    contains=re.compile(r"^\s*test\s+(?:\"[^\"\n]*\"|\w+)?\s*\{", re.MULTILINE),
)


# Integration tests the build defines: run steps that check what the program does (upstream #482).
ZIG_BUILD_TESTS = TestFiles(
    name="run steps with checks in build.zig",
    languages=ZIG,
    path=re.compile(r"(?:^|/)build\.zig$"),
    contains=re.compile(r"\.(?:addCheck|expectExitCode|expectStdOutEqual|expectStdErrEqual)\s*\("),
)
TEST_STEPS = "Zig test steps"
_STEP = re.compile(r"\b(\w+)\s*=\s*b\.step\(\s*\"([^\"]+)\"")
_DEPENDS = re.compile(r"\b(\w+)\.dependOn\(\s*&?(\w+)(?:\.step)?\s*\)")


def _read_test_steps(path: str, text: str) -> Iterator[Setting]:
    """Build steps that depend, at any depth, on the `test` (or a `test-*`) step."""
    steps = dict(_STEP.findall(text))
    edges = _DEPENDS.findall(text)
    running = {variable for variable, name in steps.items() if re.fullmatch(r"test(?:[-_].*)?", name)}
    while grown := {step for step, needed in edges if needed in running} - running:
        running |= grown
    found = sorted({steps[variable] for variable in running if variable in steps} - {"test"})
    return settings(TEST_STEPS, path, ((name, True) for name in found), heuristic=True)


ZIG_TEST_STEPS = SettingsReader(name=TEST_STEPS, files=(BUILD_FILE,), read=_read_test_steps)


def _runs_tests(command: Command) -> bool:
    """`zig build test` (the `test` step) or `zig test <file>`."""
    argv = resolved(command)
    if starts_with(argv, ("zig", "test")) is not None:
        return True
    return starts_with(argv, ("zig", "build")) is not None and "test" in argv[2:]


def _zig_tests(command: Command, facts: Facts) -> Run | None:
    """`_runs_tests`, or `zig build` of a step that runs the `test` step."""
    if _runs_tests(command):
        return tested()
    argv = resolved(command)
    built = argv[2:] if starts_with(argv, ("zig", "build")) is not None else ()
    read = [setting for setting in facts.settings(TEST_STEPS) if setting.key in built]
    return tested(read=read) if read else None


ZIG_TEST = test_runner(
    name="zig build test",
    languages=ZIG,
    how="zig build test (or zig test <your root .zig file>)",
    runs=_zig_tests,
    tests=tests_of(ZIG_TEST_FILES.name, ZIG_BUILD_TESTS.name),
    reads=(TEST_STEPS,),
)


def _under_kcov(command: Command) -> bool:
    """`zig test --test-cmd kcov …` runs the test binary under kcov."""
    return "kcov" in option_values(resolved(command), "--test-cmd") and _runs_tests(command)


KCOV = kcov_tool(
    ZIG, how="zig test <your root .zig file> --test-cmd kcov --test-cmd kcov-output --test-cmd-bin", wrapped=_under_kcov
)


# --- Formatting -----------------------------------------------------------------------------------------------------

# zig fmt is not configurable: `--check` fails on a file it would change; without it the file is rewritten.
ZIG_FMT = format_tool(
    name="zig fmt",
    languages=ZIG,
    can={Enforcement.CHECK: "zig fmt --check .", Enforcement.APPLY: "zig fmt ."},
    formats=flagged(("zig", "fmt"), checks=("--check",)),
    style=defined_by(),
)


# --- Hardening: release builds keep the safety checks -----------------------------------------------------------------

RELEASE_SAFE = pattern(
    "ReleaseSafe",
    r"-Doptimize=ReleaseSafe\b|(?<![\w-])-O\s*ReleaseSafe\b|\bpreferred_optimize_mode\s*=\s*\.ReleaseSafe\b"
    r"|\boptimize\s*=\s*\.ReleaseSafe\b",
)
ZIG_BUILD_SETTINGS = requirement_reader("Zig build settings", (BUILD_FILE,), (required(RELEASE_SAFE),))
PROGRAMS = "Zig programs"
_EXECUTABLE = re.compile(r"\baddExecutable\s*\(")


# The source an addExecutable builds (`.root_source_file = b.path("examples/x.zig")`).
_ROOT_SOURCE = re.compile(r'\.root_source_file\s*=\s*b\.path\(\s*"([^"]+)"')


def _read_programs(path: str, text: str) -> Iterator[Setting]:
    """Whether the build defines a non-example executable (a library has no binary to harden)."""
    for match in _EXECUTABLE.finditer(text):
        source = _ROOT_SOURCE.search(text, match.end(), match.end() + 400)
        if source is None or role(source[1]) != "example":
            yield Setting(origin=Origin(path=path), tool=PROGRAMS, key="executable", value=True)
            return


ZIG_PROGRAMS = SettingsReader(name=PROGRAMS, files=(BUILD_FILE,), read=_read_programs)


# Zig's safety checks (bounds, overflow, null, undefined behaviour) are on in Debug and ReleaseSafe only; a
# ReleaseSafe build is hardened.
HARDENING = Practice(
    name=PracticeName.HARDENING,
    languages=ZIG,
    requirements=always(required(RELEASE_SAFE)),
    reads=(ZIG_BUILD_SETTINGS.name,),
    skipped=without_program(PROGRAMS, "no Zig executable is built (no addExecutable in build.zig)"),
    words=Wording(
        kind="hardening options",
        searched="CI configuration and build.zig",
        hint="build the release with -Doptimize=ReleaseSafe (or make it the default: standardOptimizeOption(.{ "
        ".preferred_optimize_mode = .ReleaseSafe })), which keeps Zig's safety checks",
        failed="release builds drop Zig's safety checks: no ReleaseSafe build",
    ),
)

FUNCTION_LENGTH_LIMITERS = function_length_limiters(ZIG)


# --- Outputs --------------------------------------------------------------------------------------------------------

CACHE_DIRECTORY = BuildOutput(
    languages=ZIG,
    name="the Zig cache directory",
    globs=ignored_at_top_level(r"\.?zig-cache"),
    paths=directories(".zig-cache", "zig-cache"),
    hint="consider ignoring .zig-cache/ (and zig-cache/, its name before Zig 0.13)",
    artifacts=("/.zig-cache/", "/zig-cache/"),
)
OUT_DIRECTORY = directory_output("zig-out", languages=ZIG, rooted=True)


# --- Recognition and toolchains -------------------------------------------------------------------------------------

# A version (`0.14.1`, `0.15.0-dev.351+64ef45eb0`) or `master`. The setup actions' generic `version` input counts only
# after their `uses:` line; korandoru/setup-zig's is `zig-version`.
_ZIG_VERSION = r"(\d+\.\d+\.\d+(?:-dev\.\d+\+\w+)?|master|latest)"

ZIG_ECOSYSTEM = Ecosystem(
    label="Zig",
    links={"Zig": "https://ziglang.org/"},
    languages=ZIG,
    build_systems=(ZIG_BUILD,),
    source_suffixes={".zig": "Zig"},
    # A `build.zig.zon` manifest adds no language.
    ambiguous_suffixes={".zon": None},
    toolchain=toolchain_patterns(
        "Zig",
        version=_ZIG_VERSION,
        inputs=("zig-version",),
        more=(
            rf"\buses: [\w-]+/setup-zig@[^\n]*\n(?:(?!uses:)[^\n]*\n)*?version:\s*[\"']?{_ZIG_VERSION}",
            rf"\"zig(?:-version)?\":\s*\"{_ZIG_VERSION}\"",
            rf"\bzigup\s+(?:fetch|run|default)\s+{_ZIG_VERSION}",
        ),
        programs=(*subcommands("zig", "build", "test", "fmt", "run", "cc", "c++", "translate-c"), "zigup"),
        setup=("zig",),
        # mlugg/setup-zig with no `version` installs the manifest's minimum Zig.
        pinned_by=(("build.zig.zon", re.compile(r"\.minimum_zig_version\s*=\s*\"([^\"]+)\"")),),
    ),
)

ZIG_VERSIONS = versions_axis("Zig version", "Zig", ZIG, compiled=True)


# --- Fuzzing: std.testing.fuzz in a test block (`zig build test --fuzz`), or a build.zig `fuzz` step.
ZIG_FUZZ_TARGETS = FuzzTargets(
    name="std.testing.fuzz tests (or a fuzz step in build.zig)",
    languages=ZIG,
    path=re.compile(r"(?:^|/)(?:[^/]+\.zig)$"),
    contains=re.compile(r"\bstd\.testing\.fuzz\s*\(|\bb\.step\(\s*\"fuzz\""),
)


def _zig_fuzzes(command: Command, _facts: Facts) -> Run | None:
    argv = resolved(command)
    if starts_with(argv, ("zig", "build")) is None:
        return None
    steps = [word for word in argv[2:] if not word.startswith("-")]
    return fuzzed() if "--fuzz" in argv or steps[:1] == ["fuzz"] else None


ZIG_FUZZ = fuzzer(
    name="zig build fuzz",
    languages=ZIG,
    how="zig build test --fuzz (or a fuzz step: zig build fuzz)",
    runs=_zig_fuzzes,
    targets=(ZIG_FUZZ_TARGETS,),
)
