"""Platform policies: CI runs on several OSes and toolchains (`platform-matrix`); compiled code builds Debug and
Release on each platform, and each sanitizer CI runs, runs in an unoptimized and an optimized build somewhere
(`ci-build-types`, docs/rules.md: Sanitizers)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from project_validator import policy_tables, words
from project_validator.build_configurations import (
    BUILD_TYPES,
    SANITIZER_NAMES,
    UNNAMED,
    BuildConfiguration,
    supported_sanitizers,
)
from project_validator.core import Result
from project_validator.platforms import DEFAULT_VERSION
from project_validator.policy import lifted
from project_validator.questions import Answer
from project_validator.questions.platforms import Platform, PlatformAnswer

_MINIMUMS = policy_tables.load("platforms")
MINIMUM_OPERATING_SYSTEMS: int = _MINIMUMS["operating_systems"]
MINIMUM_COMPILERS: int = _MINIMUMS["toolchains"]
MINIMUM_COMBINATIONS: int = _MINIMUMS["combinations"]
DEBUG_AND_RELEASE = "Debug and Release"
REQUIREMENT = f"build {DEBUG_AND_RELEASE}"
NO_CI = "no CI configuration found"


def _add_ci(what: str) -> str:
    return f"add a CI configuration that {what}"


def _matrix(answer: PlatformAnswer) -> str:
    """What a passing matrix runs on."""
    toolchains = f"{MINIMUM_COMPILERS} {answer.axis.plural()}"
    if not answer.axis.operating_systems:
        return toolchains
    return f"{MINIMUM_OPERATING_SYSTEMS} operating systems and {toolchains}, {MINIMUM_COMBINATIONS} combinations in all"


def _shortfalls(answer: PlatformAnswer, operating_systems: set[str], toolchains: set[str]) -> list[str]:
    toolchain_requirement = (answer.axis.plural(), len(toolchains), MINIMUM_COMPILERS)
    requirements = (
        (
            ("operating systems", len(operating_systems), MINIMUM_OPERATING_SYSTEMS),
            toolchain_requirement,
            (
                f"OS/{answer.axis.noun} combinations",
                len(_counted(platform for platform, _ in answer.platforms)),
                MINIMUM_COMBINATIONS,
            ),
        )
        if answer.axis.operating_systems
        else (toolchain_requirement,)
    )
    return [f"at least {minimum} {kind} (found {found})" for kind, found, minimum in requirements if found < minimum]


_SPELLING = re.compile(r"^[~^=v]+|(?:\.x|\.0)+$")


def _version(toolchain: str) -> str:
    """A toolchain's version as one spelling: `3.x` is `3`, `1.27.0` is `1.27`, `~1.27` is `1.27`."""
    label, _, version = toolchain.rpartition(" ")
    normal = _SPELLING.sub("", version) or version
    return f"{label} {normal}" if label else normal


def _counted(platforms: Iterable[Platform]) -> set[Platform]:
    """One platform per OS and version however spelled; unpinned ("default") jobs are dropped where others pin."""
    spellings: dict[Platform, str] = {}
    for os, toolchain in sorted(platforms):
        spellings.setdefault((os, _version(toolchain)), toolchain)
    counted = {(os, toolchain) for (os, _), toolchain in spellings.items()}
    pinned = {platform for platform in counted if platform[1].rpartition(" ")[2] != DEFAULT_VERSION}
    return pinned or counted


def _uncounted(answer: PlatformAnswer, operating_systems: set[str]) -> str:
    """What the count leaves out: OSes whose jobs set up no toolchain, and jobs on runners of unknown OS."""
    clauses = []
    if answer.axis.operating_systems and (idle := [os for os in answer.unversioned if os not in operating_systems]):
        clauses.append(f"jobs on {', '.join(idle)} set up no {answer.axis.noun}")
    if answer.unplaced:
        run = "runs" if answer.unplaced == 1 else "run"
        clauses.append(f"{words.counted(answer.unplaced, 'job')} {run} on runners of unknown OS")
    return "".join(f"; {clause}" for clause in clauses)


def judge_matrix(answer: PlatformAnswer, *, allow_unknown: bool) -> Result:
    """Pass on two OSes, two toolchains and three combinations; fewer fail.

    For an axis without OSes (a database's engine versions), two toolchains pass.
    """
    if answer.answer is Answer.NO:
        return Result.failed(NO_CI, _add_ci(f"runs on at least {_matrix(answer)}"))
    # CI read only heuristically is noted; a job or matrix not read may add platforms (docs/rules.md section 1, rule 2).
    return lifted(_covered(answer), answer.unread_jobs, "what CI covers", allow_unknown=allow_unknown)


def _covered(answer: PlatformAnswer) -> Result:
    counted = _counted(platform for platform, _ in answer.platforms)
    operating_systems = {os for os, _ in counted}
    toolchains = {toolchain for _, toolchain in counted}
    axis = answer.axis
    found = f"{words.counted(len(toolchains), axis.noun)} ({', '.join(sorted(toolchains)) or 'none'})"
    summary = (
        f"{words.counted(len(operating_systems), 'OS', 'OSes')} ({', '.join(sorted(operating_systems)) or 'none'}), "
        f"{found}, {words.counted(len(counted), 'combination')}"
        if answer.axis.operating_systems
        else f"{found}, whatever the OS"
    )
    summary += _uncounted(answer, operating_systems)
    if shortfalls := _shortfalls(answer, operating_systems, toolchains):
        hint = f"add to the CI matrix, so that it runs on {_matrix(answer)}"
        failed = Result.failed(f"CI covers {summary}; expected {', '.join(shortfalls)}", hint, *answer.jobs)
        return failed.noted(*answer.notes)
    return Result.passed(f"CI covers {summary}", *answer.jobs).noted(*answer.notes)


def _shortfall(platform: Platform, configurations: frozenset[BuildConfiguration]) -> str | None:
    label = " / ".join(platform)
    if not configurations:
        return f"{label}: no build type specified"
    # Every configuration has a build type, so at most one is missing.
    built = {configuration.build_type for configuration in configurations}
    missing = next((build_type for build_type in BUILD_TYPES if build_type not in built), None)
    return None if missing is None else f"{label}: missing {missing.capitalize()}"


def _shown(sanitizer: str) -> str:
    return SANITIZER_NAMES.get(sanitizer, sanitizer)


def _sanitized(answer: PlatformAnswer) -> dict[str, set[str]]:
    """Each sanitizer CI runs, with the build types it runs in."""
    found: dict[str, set[str]] = {}
    for _, configurations in answer.platforms:
        for configuration in configurations:
            for sanitizer in configuration.sanitizers:
                found.setdefault(sanitizer, set()).add(configuration.build_type)
    return found


def _one_sided(sanitized: dict[str, set[str]]) -> list[str]:
    """The sanitizers that run in Debug builds only, or in Release builds only."""
    return [
        f"{_shown(sanitizer)} runs only in {min(kinds).capitalize()} builds"
        for sanitizer, kinds in sorted(sanitized.items())
        if len(kinds) == 1
    ]


def _could_also(answer: PlatformAnswer, sanitized: dict[str, set[str]]) -> list[str]:
    """For each combination, the sanitizers CI runs elsewhere that its compiler could run but it does not."""
    notes = []
    for (os, compiler), configurations in answer.platforms:
        runs = {sanitizer for configuration in configurations for sanitizer in configuration.sanitizers}
        supported = supported_sanitizers(compiler, os)
        if could := sorted((supported & sanitized.keys()) - runs):
            notes.append(
                f"{os} / {compiler} could also build with {', '.join(map(_shown, could))}, as CI does elsewhere"
            )
    return notes


def judge_build_types(answer: PlatformAnswer, *, allow_unknown: bool) -> Result:
    """Fail unless every platform builds Debug and Release; warn when a sanitizer runs in only one of an unoptimized
    and an optimized build, as each finds bugs the other misses; else pass. No sanitizer at all is for `sanitizers`
    to judge."""
    if answer.answer is Answer.NO:
        return Result.failed(NO_CI, _add_ci("builds Debug and Release"))
    return lifted(_build_types(answer), answer.unknowns, "which build types CI builds", allow_unknown=allow_unknown)


def _build_types(answer: PlatformAnswer) -> Result:
    combination, total = f"OS/{answer.axis.noun} combination", len(answer.platforms)
    each = f"{REQUIREMENT} on each OS and {answer.axis.noun} CI runs on"
    if not answer.platforms:
        message = f"no OS/{answer.axis.noun} combination found in what CI runs"
        return Result.failed(message, f"name the OS and the {answer.axis.noun} of each CI job, and {each}").noted(
            *answer.notes
        )
    sanitized = _sanitized(answer)
    notes = (*answer.notes, *_could_also(answer, sanitized))
    shortfalls = [
        found for platform, configurations in answer.platforms if (found := _shortfall(platform, configurations))
    ]
    if shortfalls:
        do = "does" if len(shortfalls) == 1 else "do"
        message = f"{words.share(len(shortfalls), total, combination)} {do} not {REQUIREMENT}"
        return Result.failed(message, *shortfalls, each).noted(*notes)
    build = "builds" if total == 1 else "build"
    return _built(f"{words.every(total, combination)} {build} {DEBUG_AND_RELEASE}", sanitized, notes)


def _built(built: str, sanitized: dict[str, set[str]], notes: tuple[str, ...]) -> Result:
    """Every platform builds Debug and Release: a warning when a sanitizer runs in one of them only, else a pass."""
    if one_sided := _one_sided(sanitized):
        return Result.warned(
            f"{built}, but {'; '.join(one_sided)}",
            "run each sanitizer in a Debug and in a Release build: optimization changes which bugs it can see",
            cause="core-only",
        ).noted(*notes)
    if not sanitized:
        return Result.passed(built).noted(*notes)
    names = sorted(map(_shown, sanitized))
    each = "each run" if len(names) > 1 else "run" if names == [UNNAMED] else "runs"
    return Result.passed(f"{built}; {' and '.join(names)} {each} in Debug and Release builds").noted(*notes)


__all__ = ["judge_build_types", "judge_matrix"]
