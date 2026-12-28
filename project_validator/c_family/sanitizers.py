"""C and C++ sanitizers: AddressSanitizer and UndefinedBehaviorSanitizer in at least one build configuration.

Found as `-fsanitize=address,undefined` (MSVC `/fsanitize=address`) in build files or CI commands, an option CI turns on
(cmake_template's `ENABLE_SANITIZER_*`, optionally prefixed), Meson's `b_sanitize`, or a sanitizer CI image.
ThreadSanitizer and MemorySanitizer, which cannot share a build with AddressSanitizer, are found the same ways and
count where found (alone, each warns). ThreadSanitizer is asked too in units whose build files show threads
(`policy/threads.toml`); MemorySanitizer is never asked, and is no memory checker for the rest.

Valgrind's memcheck run by CI before merge (or CTest's `MEMORYCHECK_COMMAND` found as valgrind) finds memory
errors, as AddressSanitizer does, so it meets that half: alone it warns that nothing checks undefined behaviour; with
UndefinedBehaviorSanitizer it passes."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.build_configurations import supported_sanitizers
from project_validator.build_systems.cmake.conditions import TRUE_CONSTANT, constant
from project_validator.build_systems.cmake.settled import Build, settled
from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts import ActionStep, CiJob, Command, Facts, resolved
from project_validator.facts.arguments import option_values, program
from project_validator.facts.build import Applies, BuildSetting, BuildUse, CompilerOption
from project_validator.facts.flags import flag_requirement
from project_validator.facts.paths import directory_of
from project_validator.facts.practices import (
    Evidence,
    Found,
    Place,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
)
from project_validator.facts.testing import TestFile
from project_validator.facts.tools import advisory_of, owner, reports_only
from project_validator.tools.toolchains import Flag

_LIST = r"(?:[\w-]+,)*{}(?:,[\w-]+)*"
ASAN = Flag("AddressSanitizer", rf"-fsanitize={_LIST.format('address')}|/fsanitize=address", hints=("sanitize",))
UBSAN = Flag("UndefinedBehaviorSanitizer", rf"-fsanitize={_LIST.format('undefined')}", hints=("sanitize",))
TSAN = Flag("ThreadSanitizer", rf"-fsanitize={_LIST.format('thread')}", hints=("sanitize",))
MSAN = Flag("MemorySanitizer", rf"-fsanitize={_LIST.format('memory')}", hints=("sanitize",))
# Each sanitizer's name in results, by its `-fsanitize=` name.
FLAG_NAMES = {
    "address": ASAN.name,
    "undefined": UBSAN.name,
    "thread": TSAN.name,
    "memory": MSAN.name,
    "leak": "LeakSanitizer",
}


def _option_names(sanitizer: str) -> re.Pattern[str]:
    """cmake_template's option for a sanitizer, optionally with a project prefix (`myproject_`)."""
    return re.compile(rf"(?:^|_)ENABLE_SANITIZER_{sanitizer}$")


_OPTIONS = {
    ASAN.name: _option_names("ADDRESS"),
    UBSAN.name: _option_names("UNDEFINED(?:_BEHAVIOR)?"),
    TSAN.name: _option_names("THREAD"),
    MSAN.name: _option_names("MEMORY"),
}
# Each sanitizer's short name, as `-fsanitize=`, Meson's `b_sanitize` and the fuzzing actions' `sanitizer` give it.
_SHORT = {ASAN.name: "address", UBSAN.name: "undefined", TSAN.name: "thread", MSAN.name: "memory"}


def option_sanitizers(facts: Facts, build: Build, definitions: Mapping[str, str]) -> frozenset[str]:
    """The sanitizers whose CMake option (cmake_template's `ENABLE_SANITIZER_*`, optionally prefixed) is on in `build`,
    configured with `definitions`: by the option's default for that compiler and platform, unless CI defines it."""
    names = {setting.name for setting in facts.of(BuildSetting) if setting.build_system == "CMake"}
    return frozenset(
        _SHORT[flag]
        for flag, option in _OPTIONS.items()
        for name in names
        if option.search(name) and settled(name, build, definitions, facts)
    )


def _configured(flag: Flag) -> tuple[str, ...]:
    """CI command-line settings that turn the sanitizer on: the CMake option or Meson's `-Db_sanitize=...`."""
    option = _OPTIONS[flag.name].pattern.removeprefix("(?:^|_)").removesuffix("$")
    return (rf"\w*{option}(?::BOOL)?={TRUE_CONSTANT}", rf"b_sanitize={_LIST.format(_SHORT[flag.name])}\b")


def _settings(flag: Flag) -> tuple[Found]:
    """Build settings that turn the sanitizer on: the option defaulting to on, or `b_sanitize` naming it."""
    option, value = _OPTIONS[flag.name], _SHORT[flag.name]

    def found(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
        for setting in facts.of(BuildSetting):
            cmake = setting.build_system == "CMake" and option.search(setting.name) and constant(setting.value)
            meson = (
                setting.build_system == "Meson" and setting.name == "b_sanitize" and value in setting.value.split(",")
            )
            if cmake or meson:
                yield Evidence(setting.origin.path, setting.applies.requires)

    return (found,)


# R images that build native code with sanitizers, as CRAN does: rocker's r-devel-san (ASan and UBSan),
# r-devel-ubsan-clang (UBSan only), and similarly named project images (`r-devel-gcc-san`).
_IMAGES = {
    ASAN.name: re.compile(r"(?:^|/)r-devel(?:-(?:gcc|clang))?-san(?::|$)"),
    UBSAN.name: re.compile(r"(?:^|/)r-devel(?:-(?:gcc|clang))?-(?:san|ubsan-clang)(?::|$)"),
}


def _images(flag: Flag) -> Found:
    """CI jobs running in an image whose compilers build with the sanitizer."""
    image = _IMAGES[flag.name]

    def found(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
        for job in facts.of(CiJob):
            if job.image and image.search(job.image):
                yield Evidence(f"CI ({job.origin.path}: {job.image})")

    return found


# memcheck, valgrind's default tool; another `--tool=` (callgrind, massif) checks nothing.
_VALGRIND_TOOL = re.compile(r"--tool=(\S+)")


# CTest's dashboards that run the memory check step, as `-T memcheck` does (CMake's cmCTest.cxx; upstream #732).
_MEMCHECK_DASHBOARD = re.compile(r"(?:Experimental|Nightly|Continuous)(?:MemCheck|Purify)|(?:Nightly)?MemoryCheck")


def _memcheck(argv: tuple[str, ...]) -> bool:
    """Whether a command runs memcheck: `valgrind …`, `ctest -T memcheck` or `-D <Model>MemCheck`,
    `meson test --wrapper valgrind`."""
    name = program(argv)
    line = " ".join(argv)
    tools = _VALGRIND_TOOL.findall(line)
    if tools and "memcheck" not in tools:
        return False
    if name == "valgrind":
        return True
    if name == "ctest":
        # The memory check is the action `-T` names; `-R memcheck` and `-L memcheck` only select tests (#836).
        actions = option_values(argv, "-T", "--test-action")
        dashboards = option_values(argv, "-D", "--dashboard")
        memcheck = any(action.lower() == "memcheck" for action in actions)
        return memcheck or any(map(_MEMCHECK_DASHBOARD.fullmatch, dashboards))
    if name == "meson":
        # The wrapper's own command line must make valgrind fail on memory errors (#820).
        wrappers = option_values(argv, "--wrapper", "--wrap")
        return any(_wrapped_valgrind(wrapper) for wrapper in wrappers)
    return False


def _wrapped_valgrind(wrapper: str) -> bool:
    words = tuple(wrapper.split())
    return program(words) == "valgrind" and not reports_only(words)


def _valgrind(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    """CI commands that run valgrind's memcheck and can fail a change before merge, and CTest's memory checker found
    as valgrind in the build files (behind an option, like a sanitizer flag)."""
    for command in facts.of(Command):
        if not advisory_of(command) and _memcheck(resolved(command)):
            yield Evidence(f"CI ({command.origin.path}: valgrind memcheck)", shown="valgrind memcheck")
    for setting in facts.of(BuildSetting):
        if setting.name == "MEMORYCHECK_COMMAND" and PurePosixPath(setting.value).name == "valgrind":
            yield Evidence(setting.origin.path, setting.applies.requires, shown="valgrind memcheck")


# The sanitizer ClusterFuzzLite and CIFuzz build fuzzers with, unless `sanitizer:` says.
_FUZZ_DEFAULT = "address"
_FUZZ_SANITIZERS = {name: _SHORT[name] for name in (ASAN.name, UBSAN.name)}
# What fuzz targets running under a sanitizer is shown as: only what they reach (docs/rules.md section 2), so it warns.
FUZZED = "fuzz targets"


def _fuzzed(flag: Flag) -> Found:
    """ClusterFuzzLite or CIFuzz running the fuzzers under the sanitizer, where they can fail a change."""
    from project_validator.c_family.fuzzing import C_FUZZ_TARGETS
    from project_validator.questions.fuzzing import FUZZING_RUNNERS

    wanted = _FUZZ_SANITIZERS[flag.name]

    def found(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
        # Only the languages the fuzz targets are written in: the fuzzers reach nothing else.
        languages = frozenset(test.language for test in facts.of(TestFile) if test.kind == C_FUZZ_TARGETS.name)
        for step in facts.of(ActionStep) if languages else ():
            runner = FUZZING_RUNNERS.get(step.uses.partition("@")[0])
            if runner and not step.advisory and step.inputs.get("sanitizer", _FUZZ_DEFAULT).strip() == wanted:
                yield Evidence(f"CI ({step.origin.path}: {runner})", shown=f"{runner} {FUZZED}", languages=languages)

    return found


def threaded(facts: Facts, at: Place | None) -> bool:
    """Whether the unit's build files (any, when `at` is None) show threads: a name or option `policy/threads.toml`
    lists."""
    units = facts.shared("threaded units", lambda: _threaded_units(facts))
    return bool(units) if at is None else at[1] in units


def _threaded_units(facts: Facts) -> frozenset[str]:
    from project_validator.facts.structure import Unit  # structure imports the ecosystems, which import this

    markers = policy_tables.load("threads")
    found: tuple[BuildUse | CompilerOption, ...] = (
        *(use for use in facts.of(BuildUse) if use.name in markers.get(use.kind, ())),
        *(option for option in facts.of(CompilerOption) if option.option in markers["options"]),
    )
    paths = (marker.origin.path for marker in found if _tsan_runs(marker.applies))
    units = tuple(unit.directory for unit in facts.of(Unit))
    return frozenset(owner(directory_of(path), units) for path in paths)


def _tsan_runs(applies: Applies) -> bool:
    """Whether a build `applies` allows has a toolchain that can run ThreadSanitizer (#709)."""
    return any(
        "thread" in supported_sanitizers(compiler, platform)
        for compiler in applies.allowed("compilers")
        for platform in applies.allowed("platforms")
    )


def _also(flag: Flag) -> tuple[Found, ...]:
    """What else meets the sanitizer's requirement: build settings, and for ASan and UBSan sanitizer images and fuzz
    targets (TSan and MSan have neither), and for ASan valgrind's memcheck."""
    if flag in (TSAN, MSAN):
        return _settings(flag)
    return (*_settings(flag), _images(flag), _fuzzed(flag), *((_valgrind,) if flag is ASAN else ()))


def _requirement(flag: Flag) -> Requirement:
    found = flag_requirement(
        flag, C_FAMILY, configured=_configured(flag), configured_hints=("SANITIZER", "b_sanitize"), also=_also(flag)
    )
    asked = {TSAN.name: threaded, MSAN.name: _nowhere}.get(flag.name)
    return found if asked is None else replace(found, asked=asked)


def _nowhere(_facts: Facts, _at: Place | None) -> bool:
    return False


# Asked for in a unit with threads when missing: TSan needs a build of its own.
TSAN_HINT = "ThreadSanitizer cannot share a build with AddressSanitizer: add a CI job building with -fsanitize=thread"

SANITIZERS = Practice(
    name=PracticeName.SANITIZERS,
    languages=C_FAMILY,
    requirements=always(*(_requirement(flag) for flag in (ASAN, UBSAN, TSAN, MSAN))),
    reads=("CMake", "Meson"),
    words=Wording(
        kind="sanitizers",
        searched="the build files or CI configuration",
        hint="build with -fsanitize=address,undefined (MSVC: /fsanitize=address) in at least one configuration, "
        "behind an option CI turns on (Meson: -Db_sanitize=address,undefined)",
    ),
)
