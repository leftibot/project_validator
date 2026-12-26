"""The C and C++ static analyzers (clang-tidy, cppcheck, Clang Static Analyzer); any one running is enough.

Each runs directly, through a launcher or action, or within the build when CMake sets `CMAKE_<LANG>_CLANG_TIDY` or
`CMAKE_<LANG>_CPPCHECK` (or the target property).
"""

from __future__ import annotations

import re
from dataclasses import replace

from project_validator.build_systems.cmake.build import cmake_configures
from project_validator.build_systems.cmake.settled import UNKNOWN_BUILD, job_definitions, may_hold, must_hold
from project_validator.ecosystems.model import C_AND_CXX, C_FAMILY
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import before_separator, option_values, program
from project_validator.facts.build import BuildSetting
from project_validator.facts.expansion import Action, fixed_runs
from project_validator.facts.scopes import Reached, joined
from project_validator.facts.tools import Claim, Run, defined_by, starts, unexpanded, when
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
_CPPCHECK_RUN = _analyzer(re.compile(r"cppcheck(?:-htmlreport)?"), "CPPCHECK")
# `--error-exitcode=<n>` with n not 0: without it cppcheck exits 0 whatever it finds.
_ERROR_EXIT_CODE = re.compile(r"--error-exitcode=0*[1-9]\d*")


def _cppcheck(command: Command, facts: Facts) -> Run | None:
    """A cppcheck run, advisory unless its command line gives a non-zero `--error-exitcode`: its own, or each
    language's `CMAKE_<LANG>_CPPCHECK` the configure sets (CMake fails the build only on cppcheck's exit; #781). The
    build files' `set` and `list(APPEND)` of one are read together as its command line, where their switches may hold;
    a variable may give the code, which is then not known."""
    run = _CPPCHECK_RUN(command, facts)
    if run is None:
        return None
    argv = resolved(command)
    lines = _cppcheck_lines(command, facts) if cmake_configures(argv) else [before_separator(argv)]
    if lines and all(any(_ERROR_EXIT_CODE.fullmatch(word) for word in line) for line in lines):
        return run
    if unread := [word for line in lines for word in line if unexpanded(word)]:
        unsettled = f"whether cppcheck can fail CI: {', '.join(unread)} may give its --error-exitcode"
        return replace(run, unsettled=unsettled)
    return replace(run, advisory="no --error-exitcode")


# The commands that add to a variable's value (`list(APPEND)`, `string(APPEND)`), rather than give it one.
_APPENDS = (("list",), ("string",))


def _cppcheck_lines(command: Command, facts: Facts) -> list[tuple[str, ...]]:
    """Each command line a language's `CMAKE_<LANG>_CPPCHECK` may have in a CMake configure: from its `-D`, else from
    the build files' settings whose switches its `-D` definitions leave able to hold. Each `set` that may hold is one
    line (an if/else's two branches are two); a `list(APPEND)` or `string(APPEND)` adds to each, and one that may not
    happen also leaves each as it was."""
    argv = resolved(command)
    given = [word.partition("=")[2] for word in argv if re.match(r"-DCMAKE_\w+_CPPCHECK(?::\w+)?=.", word)]
    if given:
        return [tuple(value.split(";")) for value in given]
    definitions = job_definitions(command.job, facts)
    build = UNKNOWN_BUILD  # the job's compilers are not known here
    lines: dict[str, list[tuple[str, ...]]] = {}
    for setting in _analyzer_settings(facts, "CPPCHECK"):
        requires = setting.applies.requires
        if not may_hold(requires, build, definitions, facts):
            continue
        words, language = tuple(setting.value.split(";")), lines.setdefault(setting.name, [])
        if not any(setting.origin.at[: len(kind)] == kind for kind in _APPENDS):
            language.append(words)
            continue
        kept = [] if must_hold(requires, build, definitions, facts) else language
        language[:] = [*kept, *(line + words for line in language)]
    return [line for language in lines.values() for line in language]


CPPCHECK = analyzer(
    name="cppcheck",
    languages=C_AND_CXX,
    how="cppcheck --error-exitcode=1 (CMAKE_CXX_CPPCHECK)",
    analyses=_cppcheck,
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


# cpp-linter runs clang-tidy and clang-format (with the project's .clang-tidy); clang-tidy-review runs clang-tidy.
CPP_LINTER_ACTION = Action(name="cpp-linter/cpp-linter-action", runs=fixed_runs(("clang-tidy",)))
CLANG_TIDY_REVIEW_ACTION = Action(name="ZedThree/clang-tidy-review", runs=fixed_runs(("clang-tidy",)))
# deep5050/cppcheck-action adds no exit code: only one in `other_options` fails the job on a finding (#781).
CPPCHECK_ACTION = Action(
    name="deep5050/cppcheck-action", runs=lambda inputs: (("cppcheck", *inputs.get("other_options", "").split()),)
)

# No C/C++-specific security linters here: CodeQL, GitLab SAST or semgrep scan them.
SECURITY_SCANNERS = multi_language_scanners(C_FAMILY)
