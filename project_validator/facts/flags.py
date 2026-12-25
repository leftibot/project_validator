"""Compiler flags as practice requirements, met by a CI command line, a build file option (`CompilerOption`), or
something else a profile knows (fpm profiles).

A requirement searches only commands containing a hint: a literal start of the flag's spellings, or of a build
setting that sets it (`--werror`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator

from project_validator import policy_tables
from project_validator.facts import Facts
from project_validator.facts.analysis import ANALYSIS, TYPE_CHECK
from project_validator.facts.build import CompilerOption
from project_validator.facts.formatting import FORMAT
from project_validator.facts.practices import Evidence, Found, Requirement
from project_validator.facts.scopes import Reached
from project_validator.tools.toolchains import (
    WARNING_LEVEL_HINTS,
    WARNINGS_AS_ERRORS_SETTING_HINTS,
    WARNINGS_AS_ERRORS_SETTINGS,
    Flag,
    warning_level_settings,
)

# Regex metacharacters that end a spelling's literal start.
_SPECIAL = re.compile(r"[\\()\[\]{}?*+|^$.]")


def literal_starts(spellings: str) -> tuple[str, ...] | None:
    """The literal start of each alternative of `spellings` (`-std=f` of `-std=f(?:2008|2018)`); None if one has
    none (`[/-]WX`)."""
    starts = []
    for alternative in _alternatives(spellings):
        start = alternative[: match.start()] if (match := _SPECIAL.search(alternative)) else alternative
        if len(start) < 2:
            return None
        starts.append(start)
    return tuple(dict.fromkeys(starts))


def _alternatives(spellings: str) -> Iterator[str]:
    """The top-level alternatives of a regular expression."""
    depth, start = 0, 0
    escaped = False
    for index, character in enumerate(spellings):
        if escaped:
            escaped = False
        elif character == "\\":
            escaped = True
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
        elif character == "|" and depth == 0:
            yield spellings[start:index]
            start = index + 1
    yield spellings[start:]


def flag_hints(flag: Flag) -> tuple[str, ...] | None:
    return flag.hints or literal_starts(flag.spellings)


def _taking_back(flag: Flag) -> frozenset[str]:
    """Options that undo `flag` project-wide: its `-Wno-` form, or one that silences all warnings (`-w`, `/W0`)."""
    off = policy_tables.load("command_lines")["all_warnings_off"]
    if flag.name.startswith("/W"):
        return frozenset(off["msvc"])
    if flag.name.startswith("-W"):
        return frozenset({*off["gcc"], f"-Wno-{flag.name[2:]}"})
    return frozenset(off["gcc"]) if flag.name.startswith("-pedantic") else frozenset()


def build_options(flag: Flag, languages: frozenset[str]) -> Found:
    """Build file options that set `flag` for `languages` and the judged compiler, unless also undone project-wide
    (`-w`)."""

    taking_back = _taking_back(flag)

    def found(facts: Facts, compiler: str | None) -> Iterator[Evidence]:
        options = [option for option in facts.of(CompilerOption) if _sets(option, compiler, languages)]
        if any(
            option.option in taking_back and option.target is None and not option.applies.requires for option in options
        ):
            return
        for option in options:
            if flag.option.fullmatch(option.option):
                reached = None if option.reaches is None else Reached(option.build_system, option.reaches)
                yield Evidence(option.origin.path, option.applies.requires, reached=reached)

    return found


def _sets(option: CompilerOption, compiler: str | None, languages: frozenset[str]) -> bool:
    """Whether `option` applies to `languages` compiled with `compiler` (any when None)."""
    applies = option.applies
    return (compiler is None or compiler in applies.allowed("compilers")) and bool(
        applies.allowed("languages") & languages
    )


def _all(found: tuple[Found, ...]) -> Found:
    def every(facts: Facts, compiler: str | None) -> Iterator[Evidence]:
        for each in found:
            yield from each(facts, compiler)

    return every


def flag_requirement(
    flag: Flag,
    languages: frozenset[str],
    *,
    configured: Iterable[str] = (),
    configured_hints: Iterable[str] = (),
    also: Iterable[Found] = (),
) -> Requirement:
    """A requirement for `flag`: on a command line (also as an option's value, `--ghc-options=-Wall`), via a build
    setting on a command line (`configured`, searched by `configured_hints`), in build files, or found by `also`."""
    configured, configured_hints = tuple(configured), tuple(configured_hints)
    if configured and not configured_hints:
        raise ValueError(f"{flag.name}: the settings that set it need hints to be searched for")
    runs = re.compile("|".join((flag.standalone.pattern, *configured)))
    hints = flag_hints(flag)
    return Requirement(
        name=flag.name,
        runs=runs,
        found=_all((build_options(flag, languages), *also)),
        hints=() if hints is None else (*hints, *configured_hints),
        not_by=_NOT_COMPILING,
    )


# Tools that compile nothing: a flag on their command line is theirs.
_NOT_COMPILING = frozenset({FORMAT, ANALYSIS, TYPE_CHECK})


type Also = Callable[[Flag], Iterable[Found]]
"""What else sets a flag, for each flag (the fpm profile a command builds with)."""


def _nothing(_flag: Flag) -> tuple[()]:
    return ()


def flag_requirements(
    flags: Iterable[Flag],
    languages: frozenset[str],
    *,
    configured: Callable[[Flag], Iterable[str]] = _nothing,
    configured_hints: Iterable[str] = (),
    also: Also = _nothing,
) -> tuple[Requirement, ...]:
    """A `flag_requirement` for each of `flags`."""
    return tuple(
        flag_requirement(
            flag, languages, configured=configured(flag), configured_hints=configured_hints, also=also(flag)
        )
        for flag in flags
    )


def warning_requirements(
    flags: Iterable[Flag], languages: frozenset[str], *, also: Also = _nothing
) -> tuple[Requirement, ...]:
    """A compiler's strict warning flags as requirements, also met by the Meson warning level that passes them."""
    return flag_requirements(
        flags, languages, configured=warning_level_settings, configured_hints=WARNING_LEVEL_HINTS, also=also
    )


def errors_requirements(
    flag: Flag | None, languages: frozenset[str], *, also: Also = _nothing
) -> tuple[Requirement, ...]:
    """Warnings-as-errors as a requirement: the compiler's `flag` (None if unknown) or a build setting that passes it
    (`--werror`)."""
    if flag is None:
        return ()
    return flag_requirements(
        (flag,),
        languages,
        configured=lambda _flag: WARNINGS_AS_ERRORS_SETTINGS,
        configured_hints=WARNINGS_AS_ERRORS_SETTING_HINTS,
        also=also,
    )


__all__ = [
    "Also",
    "build_options",
    "errors_requirements",
    "flag_hints",
    "flag_requirement",
    "flag_requirements",
    "literal_starts",
    "warning_requirements",
]
