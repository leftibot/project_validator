"""The C and C++ static analyzers (clang-tidy, cppcheck, Clang Static Analyzer); any one running is enough.

Each runs directly, through a launcher or action, or within the build when CMake sets `CMAKE_<LANG>_CLANG_TIDY` or
`CMAKE_<LANG>_CPPCHECK` (or the target property).
"""

from __future__ import annotations

import re
from dataclasses import replace

from project_validator.build_systems.cmake.build import cmake_configures
from project_validator.ecosystems.model import C_AND_CXX, C_FAMILY
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import before_separator, option_values, program
from project_validator.facts.build import BuildSetting
from project_validator.facts.expansion import Action
from project_validator.facts.scopes import Reached, joined
from project_validator.facts.tools import Claim, Run, defined_by, starts, when
from project_validator.tools.scanners import multi_language_scanners

# A CMake variable (or target property) that runs an analyzer on every file the build compiles.
_ANALYZER_SETTING = re.compile(r"(?:CMAKE_)?(?:C|CXX|OBJC|OBJCXX)_(CLANG_TIDY|CPPCHECK)")


def _analyzer_settings(facts: Facts, variable: str) -> list[BuildSetting]:
    """The CMake settings (variables, target properties, presets) that run the analyzer `variable`."""
    found = (setting for setting in facts.of(BuildSetting) if setting.value and setting.build_system == "CMake")
    return [
        setting for setting in found if (match := _ANALYZER_SETTING.fullmatch(setting.name)) and match[1] == variable
    ]


def _analyzer(programs: re.Pattern[str], variable: str) -> Claim:
    """A run of the analyzer `programs`, or a CMake configure whose build runs it (`variable` set on the command line,
    or in CMake files and presets: then on the targets those settings reach)."""

    def analyses(command: Command, facts: Facts) -> Run | None:
        argv = resolved(command)
        if programs.fullmatch(program(argv)):
            return analysed()
        if not cmake_configures(argv):
            return None
        if any(re.match(rf"-DCMAKE_\w+_{variable}(?::\w+)?=.", word) for word in argv):
            return analysed()
        if not (found := _analyzer_settings(facts, variable)):
            return None
        reached = joined(None if each.reaches is None else Reached("CMake", each.reaches) for each in found)
        return replace(analysed(read=[each.origin.path for each in found]), reached=reached)

    return analyses


# clang-tidy, versioned (`clang-tidy-18`), or its parallel runner.
CLANG_TIDY_PROGRAM = re.compile(r"(?:run-)?clang-tidy(?:-\d+)?(?:\.py)?")
_CLANG_TIDY_RUN = _analyzer(CLANG_TIDY_PROGRAM, "CLANG_TIDY")
# clang-tidy's options that name the checks to run, or the configuration that names them.
_NAMES_CHECKS = ("-checks", "--checks", "-config", "--config", "-config-file", "--config-file")


def _clang_tidy(command: Command, facts: Facts) -> Run | None:
    """A clang-tidy run. It names its rules when its command line gives its checks or its configuration, to
    clang-tidy itself or in the build's `CMAKE_<LANG>_CLANG_TIDY` (a `;`-separated command line; upstream #780)."""
    run = _CLANG_TIDY_RUN(command, facts)
    if run is None:
        return None
    argv = resolved(command)
    given = list(before_separator(argv))
    if cmake_configures(argv):
        given += [setting.value for setting in _analyzer_settings(facts, "CLANG_TIDY")]
    words = tuple(word for found in given for word in found.split(";"))
    return replace(run, names_rules=any(option_values(words, *_NAMES_CHECKS)))


CLANG_TIDY = analyzer(
    name="clang-tidy",
    languages=C_FAMILY,
    how="clang-tidy (CMAKE_CXX_CLANG_TIDY, checks chosen in a .clang-tidy)",
    analyses=_clang_tidy,
    rules=defined_by(files=("clang-tidy",), default=False),
    reads=("CMake",),
)
CPPCHECK = analyzer(
    name="cppcheck",
    languages=C_AND_CXX,
    how="cppcheck (CMAKE_CXX_CPPCHECK)",
    analyses=_analyzer(re.compile(r"cppcheck(?:-htmlreport)?"), "CPPCHECK"),
    reads=("CMake",),
)

_SCAN_BUILD = re.compile(r"scan-build(?:-\d+)?")


def _scan_build(command: Command, _facts: Facts) -> Run | None:
    """`scan-build --status-bugs` fails on any finding; without the flag it only reports, so it is advisory
    (upstream #282)."""
    argv = resolved(command)
    if not _SCAN_BUILD.fullmatch(program(argv)):
        return None
    return analysed(advisory="" if "--status-bugs" in argv else "it only reports without --status-bugs")


SCAN_BUILD = analyzer(
    name="scan-build",
    languages=C_FAMILY,
    how="scan-build --status-bugs (the Clang Static Analyzer)",
    analyses=_scan_build,
)
# Coverity Scan (cov-build) uploads to scan.coverity.com, which reports but never fails CI: advisory (upstream #282).
COVERITY_SCAN = analyzer(
    name="Coverity Scan",
    languages=C_FAMILY,
    how="",  # recognised where a project uses it, never suggested: it can only warn
    analyses=when(starts(("cov-build",)), lambda: analysed(advisory="it uploads to Coverity Scan, which reports")),
)


def _runs_clang_tidy(inputs: object) -> tuple[tuple[str, ...], ...]:
    return (("clang-tidy",),)


# cpp-linter runs clang-tidy and clang-format (with the project's .clang-tidy); clang-tidy-review runs clang-tidy.
CPP_LINTER_ACTION = Action(name="cpp-linter/cpp-linter-action", runs=_runs_clang_tidy)
CLANG_TIDY_REVIEW_ACTION = Action(name="ZedThree/clang-tidy-review", runs=_runs_clang_tidy)
CPPCHECK_ACTION = Action(name="deep5050/cppcheck-action", runs=lambda _inputs: (("cppcheck",),))

# No C/C++-specific security linters here: CodeQL, GitLab SAST or semgrep scan them.
SECURITY_SCANNERS = multi_language_scanners(C_FAMILY)
