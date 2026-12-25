"""C and C++ compiler flags: strict warnings, warnings as errors and hardening, for each compiler CI builds with."""

from __future__ import annotations

from collections.abc import Callable

from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts import Facts
from project_validator.facts.flags import errors_requirements, flag_requirements, warning_requirements
from project_validator.facts.jobs import Job
from project_validator.facts.practices import Practice, PracticeName, Requirement, Wording, requirement_reader
from project_validator.tools.toolchains import (
    FHARDENED,
    GCC_HARDENING,
    MSVC_HARDENING,
    Flag,
    hardening_flags,
    warning_flags,
    warnings_as_errors_flag,
)

# Flags other ecosystems pass to the native code they compile (R's Makevars, a gem's extconf.rb) (upstream #186).
NATIVE_FLAGS_FILES = ("Makevars", "Makevars.in", "Makevars.win", "Makevars.ucrt", "extconf.rb")
NATIVE_BUILD_FLAGS = requirement_reader(
    "native build flags",
    NATIVE_FLAGS_FILES,
    (
        *warning_requirements(warning_flags("gcc"), C_FAMILY),
        *errors_requirements(warnings_as_errors_flag("gcc"), C_FAMILY),
        *flag_requirements(hardening_flags("gcc"), C_FAMILY),
    ),
)
# Readers of the build files that hold compiler flags.
BUILD_FILES = ("CMake", "Meson", "Autotools", NATIVE_BUILD_FLAGS.name)


# --- warnings and warnings as errors


def builds_c_or_cxx(job: Job) -> bool:
    """Whether a job builds C or C++: yes if it names a compiler; with only the runner's default compiler, unless it
    uses another ecosystem's tools and no C or C++ ones."""
    return not job.default_compiler or not job.ecosystems or bool(C_FAMILY & job.ecosystems)


def ci_compilers(facts: Facts) -> tuple[str, ...]:
    """The compilers CI builds C or C++ with; GCC if CI names none."""
    found = {compiler for job in facts.of(Job) if builds_c_or_cxx(job) for compiler in job.compilers}
    return tuple(sorted(found)) or ("gcc",)


def _warnings(language: str) -> Callable[[Facts, str | None], tuple[Requirement, ...]]:
    return lambda _facts, compiler: warning_requirements(warning_flags(compiler or "gcc"), frozenset({language}))


def _errors(language: str) -> Callable[[Facts, str | None], tuple[Requirement, ...]]:
    return lambda _facts, compiler: errors_requirements(
        warnings_as_errors_flag(compiler or "gcc"), frozenset({language})
    )


def _warnings_practice(language: str) -> Practice:
    """Strict warnings for `language` alone: C++ flags (`CMAKE_CXX_FLAGS`, `$<COMPILE_LANGUAGE:CXX>`) do not cover C,
    nor C flags C++."""
    return Practice(
        name=PracticeName.WARNINGS,
        languages=frozenset({language}),
        requirements=_warnings(language),
        reads=BUILD_FILES,
        compilers=ci_compilers,
        words=Wording(
            kind="compiler warning flags",
            separator=" ",
            hint="enable -Wall -Wextra -Wpedantic -Wshadow -Wconversion (MSVC: /W4 /permissive-) for each compiler "
            "CI uses",
        ),
    )


def _errors_practice(language: str) -> Practice:
    return Practice(
        name=PracticeName.WARNINGS_AS_ERRORS,
        languages=frozenset({language}),
        requirements=_errors(language),
        any_one=True,
        reads=BUILD_FILES,
        compilers=ci_compilers,
        words=Wording(
            kind="warnings as errors",
            searched="CI configuration or the build files",
            hint="add -Werror (GCC/Clang) or /WX (MSVC), at least as an option (CMake: set "
            "CMAKE_COMPILE_WARNING_AS_ERROR; Meson: werror=true)",
        ),
    )


C_WARNINGS, CXX_WARNINGS = _warnings_practice("C"), _warnings_practice("C++")
OBJC_WARNINGS, OBJCXX_WARNINGS = _warnings_practice("Objective-C"), _warnings_practice("Objective-C++")
C_WARNINGS_AS_ERRORS, CXX_WARNINGS_AS_ERRORS = _errors_practice("C"), _errors_practice("C++")
OBJC_WARNINGS_AS_ERRORS, OBJCXX_WARNINGS_AS_ERRORS = _errors_practice("Objective-C"), _errors_practice("Objective-C++")

# --- hardening

# C++ standard library assertions: hardening for C++ and Objective-C++ only.
CXX_LIBRARY_HARDENING = frozenset({"_GLIBCXX_ASSERTIONS or _LIBCPP_HARDENING_MODE"})
_WITH_CXX_LIBRARY = frozenset({"C++", "Objective-C++"})


def _hardening_flags(language: str, compiler: str) -> tuple[Flag, ...]:
    flags = hardening_flags(compiler)
    if language in _WITH_CXX_LIBRARY:
        return flags
    return tuple(flag for flag in flags if flag.name not in CXX_LIBRARY_HARDENING)


def _hardening(language: str) -> Callable[[Facts, str | None], tuple[Requirement, ...]]:
    return lambda _facts, compiler: flag_requirements(
        _hardening_flags(language, compiler or "gcc"), frozenset({language})
    )


def _hardening_practice(language: str) -> Practice:
    """Hardening for `language`; C is not asked for the C++ standard library's assertions."""
    library = language in _WITH_CXX_LIBRARY
    gcc = [flag.name for flag in GCC_HARDENING if library or flag.name not in CXX_LIBRARY_HARDENING]
    return Practice(
        name=PracticeName.HARDENING,
        languages=frozenset({language}),
        requirements=_hardening(language),
        reads=BUILD_FILES,
        compilers=ci_compilers,
        words=Wording(
            kind="hardening options",
            hint=f"enable {FHARDENED} (GCC 14+) or {', '.join(gcc)}; for MSVC "
            f"{', '.join(flag.name for flag in MSVC_HARDENING)}",
        ),
    )


C_HARDENING, CXX_HARDENING = _hardening_practice("C"), _hardening_practice("C++")
OBJC_HARDENING, OBJCXX_HARDENING = _hardening_practice("Objective-C"), _hardening_practice("Objective-C++")
