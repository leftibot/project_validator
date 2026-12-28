"""C and C++ compiler flags (GCC-like and MSVC): strict warnings, warnings as errors, and hardening.

Build systems translate their settings into these flags; the C and C++ practices ask for them per compiler.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass

GCC_LIKE = frozenset({"gcc", "clang", "appleclang", "intel", "flang", "emscripten"})
MSVC = "msvc"


@dataclass(frozen=True, slots=True)
class Flag:
    """A compiler flag, its `name` in messages, and the regex of spellings that set it."""

    name: str
    spellings: str
    # Text every spelling contains, for a quick pre-check (empty: not known).
    hints: tuple[str, ...] = ()
    # Spellings read in build files only: GCC's old `-W` for `-Wextra` is often another tool's option on a CI line.
    in_build_files: str = ""

    @property
    def option(self) -> re.Pattern[str]:
        """The flag as a whole build-file option."""
        also = f"|{self.in_build_files}" if self.in_build_files else ""
        return re.compile(rf"(?:{self.spellings}{also})")

    @property
    def standalone(self) -> re.Pattern[str]:
        """The flag in a command line, standing alone (not `-Werror=format`) or as a value (`CXXFLAGS=-Wall`)."""
        return re.compile(rf"(?<![\w/:-])(?:{self.spellings})(?![\w=:-])")


# Clang's -Weverything turns on every warning, the strict set among them.
_EVERYTHING = "-Weverything"
GCC_WARNINGS = (
    Flag("-Wall", f"-Wall|{_EVERYTHING}"),
    Flag("-Wextra", f"-Wextra|{_EVERYTHING}", in_build_files="-W"),
    Flag("-Wpedantic", f"-Wpedantic|-pedantic(?:-errors)?|{_EVERYTHING}"),
    Flag("-Wshadow", f"-Wshadow(?:=global)?|{_EVERYTHING}"),
    Flag("-Wconversion", f"-Wconversion|{_EVERYTHING}"),
)
MSVC_WARNINGS = (Flag("/W4", "/W4|/Wall"), Flag("/permissive-", "/permissive-"))
GCC_WARNINGS_AS_ERRORS = Flag("-Werror", "-Werror")
MSVC_WARNINGS_AS_ERRORS = Flag("/WX", "[/-]WX", ("/WX", "-WX"))


# Binary hardening flags, GCC-like and MSVC.
GCC_HARDENING = (
    Flag("_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE(?:=[1-9])?", ("_FORTIFY_SOURCE",)),
    Flag("-fstack-protector-strong", "-fstack-protector-(?:strong|all)", ("-fstack-protector-",)),
    Flag("-fcf-protection", "-fcf-protection(?:=(?:full|branch|return|check))?", ("-fcf-protection",)),
    Flag("-fstack-clash-protection", "-fstack-clash-protection", ("-fstack-clash-protection",)),
    Flag(
        "_GLIBCXX_ASSERTIONS or _LIBCPP_HARDENING_MODE",
        "-D_GLIBCXX_ASSERTIONS(?:=1)?|-D_LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_(?:FAST|EXTENSIVE|DEBUG)",
        ("_GLIBCXX_ASSERTIONS", "_LIBCPP_HARDENING_MODE"),
    ),
)
MSVC_HARDENING = (
    Flag("/sdl", "/sdl", ("/sdl",)),
    Flag("/guard:cf", "/guard:cf", ("/guard:cf",)),
    Flag("/DYNAMICBASE", "(?i:/DYNAMICBASE)", ("/DYNAMICBASE", "/dynamicbase", "/DynamicBase")),
    Flag("/CETCOMPAT", "(?i:/CETCOMPAT)", ("/CETCOMPAT", "/cetcompat", "/CETCompat")),
)
# GCC 14's -fhardened turns on all of GCC_HARDENING; Clang has no equivalent.
FHARDENED = "-fhardened"


def with_fhardened(flags: Iterable[Flag]) -> tuple[Flag, ...]:
    """`flags`, each also set by -fhardened."""
    return tuple(Flag(flag.name, f"{flag.spellings}|{FHARDENED}", (*flag.hints, FHARDENED)) for flag in flags)


def hardening_flags(compiler: str, names: Collection[str] | None = None) -> tuple[Flag, ...]:
    """`compiler`'s hardening flags (all, or those in `names`), with -fhardened for GCC; none if unknown."""
    flags: tuple[Flag, ...] = MSVC_HARDENING if compiler == MSVC else GCC_HARDENING if compiler in GCC_LIKE else ()
    chosen = tuple(flag for flag in flags if names is None or flag.name in names)
    return with_fhardened(chosen) if compiler == "gcc" else chosen


def warning_flags(compiler: str) -> tuple[Flag, ...]:
    """The strict warning set of `compiler`; none if unknown."""
    return MSVC_WARNINGS if compiler == MSVC else GCC_WARNINGS if compiler in GCC_LIKE else ()


def warnings_as_errors_flag(compiler: str) -> Flag | None:
    return MSVC_WARNINGS_AS_ERRORS if compiler == MSVC else GCC_WARNINGS_AS_ERRORS if compiler in GCC_LIKE else None


type ByCompiler = tuple[tuple[frozenset[str], tuple[str, ...]], ...]
"""Flags by the compilers that take them."""

# What a build system's warnings-as-errors setting passes each compiler.
WARNINGS_AS_ERRORS_BY_COMPILER: ByCompiler = (
    (GCC_LIKE, (GCC_WARNINGS_AS_ERRORS.name,)),
    (frozenset({MSVC}), (MSVC_WARNINGS_AS_ERRORS.name,)),
)

# Command-line build settings that set the flags: Meson's `warning_level` (the levels passing each GCC flag) and
# `werror`, and CMake's `COMPILE_WARNING_AS_ERROR`; with the hint texts that find them.
_LEVELS = {"-Wall": "[123]|everything", "-Wextra": "[23]|everything", "-Wpedantic": "3|everything"}
# Meson's `-D` takes its option in the same word or the next.
WARNING_LEVEL_HINTS = ("warning_level=", "--warnlevel")
WARNINGS_AS_ERRORS_SETTINGS = (
    r"(?<![\w-])--werror\b|-D\s*werror=true\b",
    r"COMPILE_WARNING_AS_ERROR(?::BOOL)?=(?i:on|true|yes|1)\b",
)
WARNINGS_AS_ERRORS_SETTING_HINTS = ("--werror", "werror=", "COMPILE_WARNING_AS_ERROR")


def warning_level_settings(flag: Flag) -> tuple[str, ...]:
    """Command-line Meson warning levels that pass the GCC-style `flag`."""
    level = _LEVELS.get(flag.name)
    return (rf"(?:-D\s*warning_level=|--warnlevel[=\s])(?:{level})\b",) if level else ()


__all__ = [
    "FHARDENED",
    "GCC_HARDENING",
    "GCC_LIKE",
    "GCC_WARNINGS",
    "MSVC",
    "MSVC_HARDENING",
    "MSVC_WARNINGS",
    "WARNINGS_AS_ERRORS_BY_COMPILER",
    "WARNINGS_AS_ERRORS_SETTINGS",
    "WARNINGS_AS_ERRORS_SETTING_HINTS",
    "WARNING_LEVEL_HINTS",
    "ByCompiler",
    "Flag",
    "hardening_flags",
    "warning_flags",
    "warning_level_settings",
    "warnings_as_errors_flag",
    "with_fhardened",
]
