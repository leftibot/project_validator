"""Scala: sbt, Mill or scala-cli; the JDK and Scala versions CI runs, and the tasks it runs.

Every tool here is a task of these build tools, so a command's tasks are read once (`sbt_tasks`, `mill_tasks`,
`scala_cli_command`) and each tool looks for its own. JDK versions come from the JVM profile; a job that also names a
Scala version (`sbt ++3.3.5 test`) runs it on each JDK."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from project_validator.core import Context
from project_validator.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from project_validator.facts import CiConfiguration, Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import program
from project_validator.facts.audit import audited, auditor
from project_validator.facts.axes import ToolchainAxis, toolchain_versions
from project_validator.facts.coverage import Granularity, coverage_tool, gated_settings, reported
from project_validator.facts.expansion import CommandExpander, Expansion, Script, joined
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.jobs import Job
from project_validator.facts.outputs import BuildOutput, directory_output
from project_validator.facts.practices import (
    Evidence,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    required,
    requirement_reader,
)
from project_validator.facts.settings import SettingsReader, file_reader, matched_settings
from project_validator.facts.shell import command_line
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Condition, Run, any_of, defined_by, either, when
from project_validator.text import Pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

SCALA = frozenset({"Scala"})

SBT_FILES = ("*.sbt",)
MILL_FILES = ("build.mill", "build.sc", "build.mill.scala")
SCALA_CLI_FILES = ("project.scala",)


def _output_beside(name: str, build_files: tuple[str, ...], *parents: str) -> Callable[[Path], bool]:
    """A directory `name` beside one of `build_files`, or inside one of `parents` (sbt's `project/target`)."""

    def is_build_tree(directory: Path) -> bool:
        if directory.name != name:
            return False
        beside = any(next(directory.parent.glob(build_file), None) is not None for build_file in build_files)
        return beside or directory.parent.name in parents

    return is_build_tree


SBT = BuildSystem(
    name="sbt", files=SBT_FILES, languages=SCALA, is_build_tree=_output_beside("target", SBT_FILES, "project")
)
MILL = BuildSystem(name="Mill", files=MILL_FILES, languages=SCALA, is_build_tree=_output_beside("out", MILL_FILES))
SCALA_CLI = BuildSystem(
    name="scala-cli",
    files=SCALA_CLI_FILES,
    languages=SCALA,
    is_build_tree=_output_beside(".scala-build", SCALA_CLI_FILES),
)


# --- The tasks a command runs ---------------------------------------------------------------------------------------

# sbt options that take a value (so the value is not read as a task).
_SBT_VALUES = frozenset(
    {"--java-home", "-java-home", "-sbt-version", "--sbt-version", "-sbt-jar", "-sbt-dir", "-sbt-boot", "-ivy", "-mem"}
)
_SBT_PIECES = re.compile(r"[\s;]+")
_SCOPE = re.compile(r"^(?:[\w-]+/)+")


def sbt_tasks(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The tasks (with options) an sbt command runs, in order, including `;`-separated ones in a quoted word.
    Scopes (`core/test`) and the `+` cross prefix are dropped; `++3.3.5` and `project <name>` are not tasks."""
    if program(argv) not in ("sbt", "sbtn", "sbtx"):
        return ()
    words = iter(argv[1:])
    tasks: list[str] = []
    for word in words:
        if word in _SBT_VALUES:
            next(words, None)
            continue
        if word.startswith("-"):
            continue
        tasks.extend(piece for piece in _SBT_PIECES.split(word) if piece)
    found: list[str] = []
    pieces = iter(tasks)
    for piece in pieces:
        if piece == "project":
            next(pieces, None)
        elif piece.startswith("++"):
            continue
        elif piece.startswith("-"):
            found.append(piece)
        else:
            found.append(_SCOPE.sub("", piece.lstrip("+")))
    return tuple(found)


# `addCommandAlias("scalafixCheck", "; scalafix --check ; Test/scalafix --check")` in a build file.
_ALIAS = re.compile(r'addCommandAlias\s*\(\s*"([^"]+)"\s*,\s*"([^"]*)"')


def _sbt_aliases(command: Command, context: Context) -> list[Expansion] | None:
    """`sbt <alias>`: the commands a build-defined alias stands for, also inside a quoted `;` list."""
    argv = resolved(command)
    if program(argv) not in ("sbt", "sbtn", "sbtx"):
        return None
    path = joined(command.directory, "build.sbt")
    if not context.project.exists(path):
        return None
    aliases = dict(_ALIAS.findall(context.project.read_text(path)))
    found: list[Expansion] = [
        Script(text=command_line((argv[0], aliases[piece])), origin=Origin(path=path))
        for word in argv[1:]
        for piece in re.split(r"\s*;\s*", word.strip())
        if piece in aliases
    ]
    return found or None


SBT_ALIASES = CommandExpander(name="sbt command aliases", expand=_sbt_aliases)
_MILL_VALUES = frozenset({"-j", "--jobs", "--color", "--ticker", "-D", "--define", "--import", "--meta-level"})


def mill_tasks(argv: tuple[str, ...]) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """Each task a Mill command runs, as (selector segments, arguments): `mill __.test` is `(("__", "test"), ())`.
    A `+` starts the next task (`mill __.fix --check + __.compile`)."""
    if program(argv) != "mill":
        return ()
    words = iter(argv[1:])
    tasks: list[tuple[tuple[str, ...], list[str]]] = []
    expecting_task = True
    for word in words:
        if word in _MILL_VALUES:
            next(words, None)
        elif word == "+":
            expecting_task = True
        elif not expecting_task:
            tasks[-1][1].append(word)
        elif not word.startswith("-"):
            tasks.append((tuple(re.split(r"[./]", word)), []))
            expecting_task = False
    return tuple((segments, tuple(arguments)) for segments, arguments in tasks)


_SCALA_RUNNER_COMMANDS = frozenset({"test", "fmt", "compile", "run", "package", "doc", "fix"})


def scala_cli_command(argv: tuple[str, ...]) -> tuple[str, ...]:
    """A scala-cli (or Scala 3.5+ `scala`) subcommand and its arguments: `scala-cli test .` is `("test", ".")`."""
    name = program(argv)
    words = tuple(word for word in argv[1:] if word != "--power")
    if name == "scala-cli" or (name == "scala" and words[:1] and words[0] in _SCALA_RUNNER_COMMANDS):
        return words
    return ()


def sbt(*tasks: str, option: str | None = None) -> Condition:
    """Whether an sbt command runs one of `tasks` (with `option` after it, if given)."""

    def matches(command: Command) -> bool:
        found = sbt_tasks(resolved(command))
        return any(task in tasks for task in found) and (option is None or option in found)

    return matches


def mill(*tasks: str, option: str | None = None, within: str | None = None) -> Condition:
    """Whether a Mill selector ends in one of `tasks` (with `within` among its segments and `option`, if given)."""

    def matches(command: Command) -> bool:
        return any(
            segments[-1] in tasks
            and (within is None or within in segments[:-1])
            and (option is None or option in arguments)
            for segments, arguments in mill_tasks(resolved(command))
        )

    return matches


def scala_cli(*subcommands: str, option: str | None = None) -> Condition:
    def matches(command: Command) -> bool:
        words = scala_cli_command(resolved(command))
        return bool(words) and words[0] in subcommands and (option is None or option in words[1:])

    return matches


# --- Tests and coverage -------------------------------------------------------------------------------------------

SCALA_TEST_FILES = TestFiles(
    name="munit, ScalaTest, specs2, utest or ZIO Test suites under src/test/scala (or Mill's test/src)",
    languages=SCALA,
    path=re.compile(r"(?:^|/)(?:src/test/scala|test/src)/.+\.scala$"),
    contains=re.compile(
        r"^\s*import\s+(?:munit|org\.scalatest|org\.specs2|utest|zio\.test|org\.scalacheck|weaver|hedgehog)\b"
        r"|\bextends\s+(?:[\w.]+\.)?(?:FunSuite|ScalaCheckSuite|Any\w+Spec|\w+Spec|Specification|TestSuite|ZIOSpecDefault)\b",
        re.MULTILINE,
    ),
)

SBT_TEST = test_runner(
    name="sbt test",
    languages=SCALA,
    how="sbt test",
    runs=when(sbt("test", "testOnly", "testQuick"), tested),
    tests=tests_of(SCALA_TEST_FILES.name),
)
MILL_TEST = test_runner(
    name="mill __.test",
    languages=SCALA,
    how="mill __.test",
    runs=when(mill("test", "testOnly", "testCached"), tested),
    tests=tests_of(SCALA_TEST_FILES.name),
)
SCALA_CLI_TEST = test_runner(
    name="scala-cli test",
    languages=SCALA,
    how="scala-cli test .",
    runs=when(scala_cli("test"), tested),
    tests=tests_of(SCALA_TEST_FILES.name),
)

# sbt-scoverage's minimums (#920): its report fails below one only with `coverageFailOnMinimum := true`. The legacy
# `coverageMinimum` is on statements.
_SCOVERAGE_MINIMUMS = {
    f"coverageMinimum{counter}{scope}": Granularity.BRANCH if counter == "Branch" else Granularity.STATEMENT
    for counter in ("Stmt", "Branch")
    for scope in ("Total", "PerPackage", "PerFile")
} | {"coverageMinimum": Granularity.STATEMENT}
_FAIL_ON_MINIMUM = "coverageFailOnMinimum"
SCOVERAGE_SETTINGS = SettingsReader(
    name="scoverage",
    files=SBT_FILES,
    read=lambda path, text: matched_settings(
        "scoverage",
        path,
        _options_code(path, text),
        {
            key: (re.compile(rf"\b{key}\s*:=\s*(\S.*?)\s*,?\s*(?://.*)?$", re.MULTILINE), None)
            for key in _SCOVERAGE_MINIMUMS
        }
        | {_FAIL_ON_MINIMUM: (re.compile(rf"\b{_FAIL_ON_MINIMUM}\s*:=\s*true\b"), True)},
    ),
)


_MILL_SCOVERAGE = mill("xmlReport", "htmlReport", "consoleReport", "xmlCoberturaReport", within="scoverage")
_SBT_SCOVERAGE = sbt("coverageReport", "coverageAggregate")


def _scoverage_report(command: Command, facts: Facts) -> Run | None:
    """sbt's report gates what the build's minimums do, if it fails on them; Mill's measures only."""
    if _MILL_SCOVERAGE(command):
        return reported(Granularity.STATEMENT, Granularity.BRANCH)
    if not _SBT_SCOVERAGE(command):
        return None
    minimums = tuple(setting for setting in facts.settings("scoverage") if setting.key in _SCOVERAGE_MINIMUMS)
    fails = facts.setting("scoverage", _FAIL_ON_MINIMUM)
    gated, ungated, unread = gated_settings((_SCOVERAGE_MINIMUMS[minimum.key], minimum) for minimum in minimums)
    if fails is None and minimums:  # each minimum is in place, but fails nothing
        gated, ungated, unread = (), ", ".join(f"{minimum.key}: {minimum.value}" for minimum in minimums), ""
        ungated += f" without {_FAIL_ON_MINIMUM} := true"
    read = (*minimums, *filter(None, [fails]))
    return reported(Granularity.STATEMENT, Granularity.BRANCH, gated=gated, read=read, ungated=ungated, unread=unread)


# scoverage instruments statements and branches; JaCoCo (sbt-jacoco) counts lines and branches.
SCOVERAGE = coverage_tool(
    name="scoverage",
    languages=SCALA,
    can={
        Granularity.STATEMENT: "sbt coverage test coverageReport (or mill __.scoverage.xmlReport)",
        Granularity.BRANCH: "sbt coverage test coverageReport (or mill __.scoverage.xmlReport)",
    },
    measures=_scoverage_report,
    reads=("scoverage",),
    gates={
        Granularity.STATEMENT: "coverageMinimumStmtTotal with coverageFailOnMinimum := true",
        Granularity.BRANCH: "coverageMinimumBranchTotal with coverageFailOnMinimum := true",
    },
)
SBT_JACOCO = coverage_tool(
    name="sbt-jacoco",
    languages=SCALA,
    can={Granularity.LINE: "sbt jacoco", Granularity.BRANCH: "sbt jacoco"},
    measures=when(
        sbt("jacoco", "jacocoReport", "jacocoAggregate"), lambda: reported(Granularity.LINE, Granularity.BRANCH)
    ),
)


# --- Formatting ---------------------------------------------------------------------------------------------------

SCALAFMT_SETTINGS = file_reader("scalafmt", (".scalafmt.conf",))


def _sbt_scalafmt(command: Command, facts: Facts) -> Run | None:
    """sbt-scalafmt: the `scalafmt*Check*` tasks check; `scalafmtAll`, `scalafmt` and `scalafmtSbt` rewrite."""
    tasks = set(sbt_tasks(resolved(command)))
    if tasks & {"scalafmtCheckAll", "scalafmtCheck", "scalafmtSbtCheck"}:
        return formatted(command, facts, checks=True)
    if tasks & {"scalafmtAll", "scalafmt", "scalafmtSbt"}:
        return formatted(command, facts, checks=False)
    return None


def _mill_scalafmt(command: Command, facts: Facts) -> Run | None:
    """Mill's ScalafmtModule: `checkFormat` and `checkFormatAll` fail; `reformat` and `reformatAll` rewrite."""
    if mill("checkFormat", "checkFormatAll")(command):
        return formatted(command, facts, checks=True)
    if mill("reformat", "reformatAll")(command):
        return formatted(command, facts, checks=False)
    return None


def _scala_cli_fmt(command: Command, facts: Facts) -> Run | None:
    """`scala-cli fmt --check` checks; plain `scala-cli fmt` rewrites."""
    words = scala_cli_command(resolved(command))
    if not words or words[0] != "fmt":
        return None
    return formatted(command, facts, checks=bool({"--check", "--test"} & set(words)))


# scalafmt refuses to run without a `.scalafmt.conf`, so its configuration is always explicit.
SCALAFMT = format_tool(
    name="scalafmt",
    languages=SCALA,
    can={
        Enforcement.CHECK: "sbt scalafmtCheckAll (or scalafmt --check, mill __.checkFormat, scala-cli fmt --check)",
        Enforcement.APPLY: "sbt scalafmtAll",
    },
    formats=either(
        flagged(("scalafmt",), checks=("--check", "--test", "--list")), _sbt_scalafmt, _mill_scalafmt, _scala_cli_fmt
    ),
    style=defined_by(files=(SCALAFMT_SETTINGS.name,), default=False),
)


# --- Warnings -----------------------------------------------------------------------------------------------------


def _setting(name: str, regex: str) -> Pattern:
    return Pattern(name, re.compile(regex, re.MULTILINE))


# sbt-tpolecat sets the whole strict set (and fatal warnings in CI mode). sbt-typelevel bundles it, and
# sbt-http4s-org bundles sbt-typelevel.
_TPOLECAT = (
    r"\bsbt-tpolecat\b|\bsbt-typelevel\b|\bsbt-http4s-org\b"
    r"|\btpolecat(?:ScalacOptions|DefaultOptionsMode|OptionsMode)\b"
)
DEPRECATION = _setting("-deprecation", rf"-deprecation\b|{_TPOLECAT}")
FEATURE = _setting("-feature", rf"-feature\b|{_TPOLECAT}")
UNCHECKED = _setting("-unchecked", rf"-unchecked\b|{_TPOLECAT}")
LINT = _setting("-Xlint or -Wunused", rf"-Xlint\b|-Wunused\b|-Ywarn-unused\b|-Wall\b|{_TPOLECAT}")
# The core (-deprecation, -feature, -unchecked; policy/warning_cores.toml), then the rest (#871).
SCALA_LINTS = (DEPRECATION, FEATURE, UNCHECKED, LINT)

FATAL_WARNINGS = _setting("-Werror", r"-Werror\b|-Xfatal-warnings\b")
TPOLECAT_CI_MODE = _setting("sbt-tpolecat's CI mode", r"\bSBT_TPOLECAT_CI\b|\bCiMode\b|\btpolecatCiMode\b")
_SCALA_WARNINGS_AS_ERRORS = (required(FATAL_WARNINGS), required(TPOLECAT_CI_MODE))

# scalac options are set in the sbt build (plugins in `project/plugins.sbt`), the Mill build, or scala-cli's
# `//> using options`. A triple-quoted string is text (e.g. an sbt command run later), not an option.
_TEXT_BLOCK = re.compile(r'"""[\s\S]*?"""(?!")|"""[\s\S]*?""""')
_PLUGIN = re.compile(r"^\s*addSbtPlugin\b.*$", re.MULTILINE)


def _options_code(path: str, text: str) -> str:
    """Build code setting the product's settings (scalac options, scoverage's minimums), without text blocks; for the
    meta-build (`project/*.sbt`), only the plugins it adds."""
    file = PurePosixPath(path)
    if file.suffix == ".sbt" and file.parent.name == "project":
        # Only the separator: every pattern searched in these lines matches within one line.
        return "\n".join(_PLUGIN.findall(text))  # pragma: no mutate
    return _TEXT_BLOCK.sub("", text)


SCALA_COMPILER_OPTIONS = requirement_reader(
    "Scala compiler options",
    (*SBT_FILES, *MILL_FILES, *SCALA_CLI_FILES, "project/*.scala"),
    (*(required(lint) for lint in SCALA_LINTS), *_SCALA_WARNINGS_AS_ERRORS),
    code=_options_code,
)

# sbt-typelevel (and sbt-http4s-org) makes warnings fatal on GitHub Actions unless `ThisBuild / tlFatalWarnings :=
# false`; turning it off for one subproject leaves the rest.
_TYPELEVEL = re.compile(r"\bsbt-typelevel(?:-settings)?\b|\bsbt-http4s-org\b")
_TYPELEVEL_LENIENT = re.compile(
    r"\b(?:ThisBuild|Global)\s*/\s*tlFatalWarnings\s*:=\s*false\b"
    r"|\btlFatalWarnings\s+in\s+(?:ThisBuild|Global)\s*:=\s*false\b"
)
TYPELEVEL = "sbt-typelevel"


def _read_typelevel(path: str, text: str) -> Iterator[Fact]:
    code = _options_code(path, text)
    if _TYPELEVEL.search(code):
        yield Setting(origin=Origin(path=path), tool=TYPELEVEL, key="plugin", value=True, heuristic=True)
    if _TYPELEVEL_LENIENT.search(code):
        yield Setting(origin=Origin(path=path), tool=TYPELEVEL, key="tlFatalWarnings", value=False, heuristic=True)


SBT_TYPELEVEL = SettingsReader(name=TYPELEVEL, files=(*SBT_FILES, "project/*.sbt"), read=_read_typelevel)


def _typelevel_fatal(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    if facts.where(Setting, tool=TYPELEVEL, key="tlFatalWarnings"):
        return
    if any(configuration.provider == "GitHub Actions" for configuration in facts.of(CiConfiguration)):
        yield from (Evidence(setting.origin.path) for setting in facts.where(Setting, tool=TYPELEVEL, key="plugin"))


TYPELEVEL_FATAL_WARNINGS = Requirement(name="sbt-typelevel's fatal warnings", found=_typelevel_fatal)

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=SCALA,
    requirements=always(*(required(lint) for lint in SCALA_LINTS)),
    reads=(SCALA_COMPILER_OPTIONS.name,),
    words=Wording(
        kind="scalac warning options",
        hint="add -deprecation, -feature, -unchecked and -Xlint (Scala 2) or -Wunused:all (Scala 3) to scalacOptions, "
        "or use sbt-tpolecat, which sets them all",
        searched="the build or CI configuration",
    ),
)
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=SCALA,
    requirements=always(*_SCALA_WARNINGS_AS_ERRORS, TYPELEVEL_FATAL_WARNINGS),
    any_one=True,
    reads=(SCALA_COMPILER_OPTIONS.name, SBT_TYPELEVEL.name),
    words=Wording(
        kind="warnings as errors",
        searched="the build or CI configuration",
        hint="add -Werror to scalacOptions, or run sbt-tpolecat in its CI mode (SBT_TPOLECAT_CI=true)",
    ),
)


# --- Analysis, security and audits -----------------------------------------------------------------------------------

SCALAFIX_SETTINGS = file_reader("scalafix", (".scalafix.conf",))

# scalafix runs the rules `.scalafix.conf` names; without one it does little.
SCALAFIX = analyzer(
    name="scalafix",
    languages=SCALA,
    how='sbt "scalafixAll --check" (or mill __.fix --check)',
    analyses=when(any_of(sbt("scalafixAll", "scalafix"), mill("fix")), analysed),
    rules=defined_by(files=(SCALAFIX_SETTINGS.name,), default=False),
)

# CodeQL does not analyse Scala; semgrep and GitLab SAST do.
SECURITY_SCANNERS = multi_language_scanners(SCALA)

# osv-scanner and trivy read no sbt build; snyk and GitLab Dependency Scanning do.
SBT_DEPENDENCY_CHECK = auditor(
    name="sbt-dependency-check",
    languages=SCALA,
    how="sbt dependencyCheck (OWASP dependency-check)",
    audits=when(sbt("dependencyCheck", "dependencyCheckAggregate", "dependencyCheckAnyProject"), audited),
)
AUDITORS = (
    SBT_DEPENDENCY_CHECK,
    *multi_ecosystem_audits(SCALA),
)

FUNCTION_LENGTH_LIMITERS = function_length_limiters(SCALA)


# --- Outputs -------------------------------------------------------------------------------------------------------


def _output(build_system: BuildSystem, directory: str, *more: str) -> BuildOutput:
    return directory_output(directory, languages=SCALA, build_systems=frozenset({build_system.name}), also=more)


SBT_TARGET = _output(SBT, "target", ".bsp/", ".bloop/", ".metals/")
MILL_OUT = _output(MILL, "out", ".bsp/")
SCALA_BUILD = _output(SCALA_CLI, ".scala-build", ".bsp/")


# --- Recognition and toolchains -----------------------------------------------------------------------------------

_SCALA_VERSION = r"(\d+\.\d+\.\d+(?:-\w+)?)"

SCALA_ECOSYSTEM = Ecosystem(
    label="Scala",
    links={"Scala": "https://www.scala-lang.org/"},
    languages=SCALA,
    build_systems=(SBT, MILL, SCALA_CLI),
    source_suffixes={".scala": "Scala"},
    # Scripts (Ammonite, Mill) are Scala once the project is; `.sbt` adds no language.
    ambiguous_suffixes={".sc": "Scala", ".sbt": None},
    toolchain=toolchain_patterns(
        "Scala",
        version=_SCALA_VERSION,
        inputs=("scala-version",),
        # sbt's `++2.13.16` or `'++ 2.13'`; not C++'s `c++17`.
        more=(
            r"(?<![\w+])\+\+\s*(\d+(?:\.\d+){0,2}(?:-\w+)?)\b",
            rf"--scala[=\s]+{_SCALA_VERSION}",
            rf"(?<![\w-])-S\s+{_SCALA_VERSION}",
        ),
        programs=("sbt", "sbtn", "mill", "scala-cli", "scalac"),
        actions=("coursier/setup-action",),
        setup=("sbt", "scala"),
    ),
)

# A Scala job without a version switch builds the version its build names.
_DEFAULT = "default"

# The Scala versions a build cross-builds: sbt's `crossScalaVersions := Seq(...)`, Mill's `Cross[Module](...)`.
_CROSS_VERSIONS = {
    "crossScalaVersions": (re.compile(r"\bcrossScalaVersions\s*:?=\s*(?:Seq|List|Vector)\(([^)]*)\)"), None),
    "Cross": (re.compile(r"\bCross\[[^\]]*\]\s*\(([^)]*)\)"), None),
}
SCALA_BUILD_SETTINGS = SettingsReader(
    name="Scala build",
    files=("build.sbt", "*.sbt", "build.sc", "build.mill"),
    read=lambda path, text: matched_settings("Scala build", path, text, _CROSS_VERSIONS),
)
_VERSION_LITERAL = re.compile(_SCALA_VERSION)


def _cross_versions(facts: Facts) -> frozenset[str]:
    """The Scala versions the build cross-builds."""
    settings = facts.where(Setting, tool=SCALA_BUILD_SETTINGS.name)
    return frozenset(version for setting in settings for version in _VERSION_LITERAL.findall(str(setting.value)))


def _cross_builds(argv: tuple[str, ...]) -> bool:
    """Whether a command builds every cross version: sbt's `+task`, or a Mill selector over all (`mill foo[_].test`)."""
    if program(argv) in ("sbt", "sbtn", "sbtx"):
        pieces = (piece for word in argv[1:] for piece in _SBT_PIECES.split(word))
        return any(piece.startswith("+") and not piece.startswith("++") for piece in pieces)
    return any(
        "__" in segment or segment == "_" or "[_]" in segment
        for segments, _ in mill_tasks(argv)
        for segment in segments
    )


def _scala_versions(job: Job, facts: Facts | None) -> set[str]:
    """The Scala versions a job builds: those it switches to, plus the cross versions when it cross-builds."""
    switched = {version for version in toolchain_versions(job.toolchains, "Scala") if version != _DEFAULT}
    if facts is not None and any(_cross_builds(resolved(command)) for command in facts.where(Command, job=job.job)):
        switched |= _cross_versions(facts)
    return switched


def _platforms(job: Job, facts: Facts | None) -> frozenset[str]:
    """A job's toolchains: each Scala version on each JDK; JDKs alone for the build's own version; Scala alone
    without a JDK."""
    scala = {f"Scala {version}" for version in _scala_versions(job, facts)}
    jdk = {f"JDK {version}" for version in toolchain_versions(job.toolchains, "JDK")}
    if scala and jdk:
        return frozenset(f"{runtime} / {language}" for runtime in sorted(jdk) for language in sorted(scala))
    return frozenset(scala | jdk) or toolchain_versions(job.toolchains, "Scala")


def _scala_platforms(job: Job) -> frozenset[str]:
    return _platforms(job, None)


def _scala_platforms_in(job: Job, facts: Facts) -> frozenset[str]:
    return _platforms(job, facts)


SCALA_VERSIONS = ToolchainAxis(
    languages=SCALA, noun="JDK or Scala version", of_job=_scala_platforms, of_job_in=_scala_platforms_in
)
