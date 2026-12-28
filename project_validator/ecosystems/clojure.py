"""Clojure and ClojureScript: built with the Clojure CLI, Leiningen, Babashka or shadow-cljs, judged by the JDK
versions CI runs and the tools it runs.

A tool run through a Clojure CLI alias (`clojure -M:test`) is recognised by the alias's name (`:test`, `:kaocha`).
"""

from __future__ import annotations

import re
from pathlib import Path

from project_validator.build_systems.model import standalone_package
from project_validator.core import Context
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands, toolchain_patterns
from project_validator.facts import Command, Facts, Origin, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import program, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.axes import ToolchainAxis, toolchain_versions
from project_validator.facts.coverage import Granularity, coverage_tool, reported
from project_validator.facts.expansion import CommandExpander, Expansion, Launched, Script, joined
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.jobs import Job
from project_validator.facts.outputs import BuildOutput, directory_output, ignored_at_top_level
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required, requirement_reader
from project_validator.facts.settings import file_reader
from project_validator.facts.shell import command_line
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by, either, starts, when
from project_validator.text import pattern
from project_validator.tools.scanners import multi_language_scanners

CLOJURE = frozenset({"Clojure"})
DEPS_EDN = "deps.edn"
PROJECT_CLJ = "project.clj"


def _is_build_tree(directory: Path) -> bool:
    """The CLI's classpath cache, Leiningen's (and tools.build's) `target`, shadow-cljs's cache."""
    if directory.name in (".cpcache", ".shadow-cljs"):
        return True
    return directory.name == "target" and any((directory.parent / name).is_file() for name in (DEPS_EDN, PROJECT_CLJ))


CLOJURE_CLI = BuildSystem(
    name="Clojure CLI",
    files=(DEPS_EDN,),
    languages=CLOJURE,
    is_build_tree=_is_build_tree,
    standalone=standalone_package,
)
LEININGEN = BuildSystem(
    name="Leiningen",
    files=(PROJECT_CLJ,),
    languages=CLOJURE,
    is_build_tree=_is_build_tree,
    standalone=standalone_package,
)
BABASHKA = BuildSystem(name="Babashka", files=("bb.edn",), languages=CLOJURE)
SHADOW_CLJS = BuildSystem(
    name="shadow-cljs", files=("shadow-cljs.edn",), languages=CLOJURE, is_build_tree=_is_build_tree
)
BUILD_SYSTEMS = frozenset({CLOJURE_CLI.name, LEININGEN.name, BABASHKA.name, SHADOW_CLJS.name})

_ALIAS = re.compile(r"^-[MXTA]:(?P<names>[\w.:-]+)$")


def cli_aliases(argv: tuple[str, ...]) -> frozenset[str]:
    """The aliases a Clojure CLI command runs (`clojure -M:test:dev` runs `test` and `dev`)."""
    if program(argv) not in ("clojure", "clj"):
        return frozenset()
    found = (match["names"].split(":") for word in argv[1:] if (match := _ALIAS.match(word)))
    return frozenset(name for names in found for name in names if name)


def _alias_matches(command: Command, regex: re.Pattern[str]) -> bool:
    return any(regex.search(alias) for alias in cli_aliases(resolved(command)))


# --- Tests and coverage ---------------------------------------------------------------------------------------------

CLOJURE_TEST_FILES = TestFiles(
    name="deftest (clojure.test) or describe (speclj) under test/",
    languages=CLOJURE,
    path=re.compile(r"(?:^|/)(?:test|spec)/.+\.clj[sc]?$|_(?:test|spec)\.clj[sc]?$"),
    contains=re.compile(r"\((?:t/|clojure\.test/|ct/)?deftest\s|\(defspec\s|\(describe\s+\"|\(deftest-\w+\s"),
)
_TEST_ALIAS = re.compile(r"test|kaocha|cloverage|coverage|cov|eftest|spec")
_TEST_RUNNERS = (
    ("lein", "test"),
    ("lein", "kaocha"),
    ("lein", "cloverage"),
    ("lein", "eftest"),
    ("lein", "spec"),
    ("bb", "test"),
    ("kaocha",),
    ("bin/kaocha",),
    ("shadow-cljs", "compile", "test"),
    ("npx", "shadow-cljs", "compile", "test"),
)


def _runs_tests(command: Command) -> bool:
    argv = resolved(command)
    if starts_with(argv, *_TEST_RUNNERS) is not None or program(argv) == "kaocha":
        return True
    return _alias_matches(command, _TEST_ALIAS)


CLOJURE_TEST = test_runner(
    name="clojure.test",
    languages=CLOJURE,
    how="clojure -M:test (or -X:test, lein test, kaocha, bb test)",
    runs=lambda command, _facts: tested() if _runs_tests(command) else None,
    tests=tests_of(CLOJURE_TEST_FILES.name),
)

_CLOVERAGE_ALIAS = re.compile(r"cloverage|coverage|^cov$")


def _cloverage(command: Command, _facts: Facts) -> Run | None:
    """cloverage form coverage: `lein cloverage`, or a CLI alias running it."""
    argv = resolved(command)
    if "cloverage" in argv or _alias_matches(command, _CLOVERAGE_ALIAS):
        return reported(Granularity.STATEMENT)
    return None


CLOVERAGE = coverage_tool(
    name="cloverage",
    languages=CLOJURE,
    can={Granularity.STATEMENT: "lein cloverage (or clojure -M:coverage, an alias running cloverage): form coverage"},
    measures=_cloverage,
)


# --- Formatting -----------------------------------------------------------------------------------------------------


def _cli_formatter(name: str, command: Command, facts: Facts) -> Run | None:
    """A formatter run through its CLI alias (`clojure -M:cljfmt check`); `check` or `fix` says how."""
    argv = resolved(command)
    if not any(alias == name for alias in cli_aliases(argv)):
        return None
    words = [word for word in argv[1:] if not word.startswith("-")]
    if "check" in words:
        return formatted(command, facts, checks=True)
    return formatted(command, facts, checks=False) if "fix" in words else None


# `lein with-profile P <task>` runs the task; a project.clj `:aliases` entry runs the task it names.
_LEIN_ALIAS = re.compile(r'"([\w.-]+)"\s*\[((?:\s*"[^"]*")+)\s*\]')


def _lein_tasks(command: Command, context: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if program(argv) != "lein" or len(argv) < 2:
        return None
    if argv[1] == "with-profile" and len(argv) > 3:
        return [Launched(argv=("lein", *argv[3:]))]
    path = joined(command.directory, "project.clj")
    if not context.project.exists(path):
        return None
    aliases = {
        name: re.findall(r'"([^"]*)"', words) for name, words in _LEIN_ALIAS.findall(context.project.read_text(path))
    }
    if argv[1] not in aliases:
        return None
    return [
        Script(text=command_line(("lein", *aliases[argv[1]], *argv[2:])), origin=Origin(path=path, at=(":aliases",)))
    ]


LEIN_TASKS = CommandExpander(name="Leiningen profiles and aliases", expand=_lein_tasks)


# cljfmt, cljstyle and zprint have defaults; `.cljfmt.edn`, `.cljstyle` and `.zprintrc` change them.
CLJFMT_SETTINGS = file_reader("cljfmt", (".cljfmt.edn", ".cljfmt.clj", "cljfmt.edn"))
CLJFMT = format_tool(
    name="cljfmt",
    languages=CLOJURE,
    can={Enforcement.CHECK: "cljfmt check (or lein cljfmt check)", Enforcement.APPLY: "cljfmt fix"},
    formats=either(
        flagged(("cljfmt",), ("lein", "cljfmt"), checks=("check",), applies=("fix",)),
        lambda command, facts: _cli_formatter("cljfmt", command, facts),
    ),
    style=defined_by(files=(CLJFMT_SETTINGS.name,)),
)
CLJSTYLE = format_tool(
    name="cljstyle",
    languages=CLOJURE,
    can={Enforcement.CHECK: "cljstyle check", Enforcement.APPLY: "cljstyle fix"},
    formats=flagged(("cljstyle",), checks=("check",), applies=("fix",)),
    style=defined_by(named=(".cljstyle",)),
)
ZPRINT = format_tool(
    name="zprint",
    languages=CLOJURE,
    can={Enforcement.CHECK: "zprint --check src/**/*.clj", Enforcement.APPLY: "zprint --write src/**/*.clj"},
    formats=flagged(("zprint",), checks=("-c", "--check"), applies=("-w", "--write")),
    style=defined_by(named=(".zprintrc", ".zprint.edn")),
)


# --- Lints and warnings ---------------------------------------------------------------------------------------------

# clj-kondo stands in for compiler warnings (the compiler only warns on reflection). It fails on warnings unless
# `--fail-level error`. Installing it (`setup-clj-kondo`, `clj-kondo:` input) is not running it.
_KONDO = r"(?<![\w/-])clj-kondo\b(?![\w-]*:)"
CLJ_KONDO = pattern("clj-kondo", rf"{_KONDO}|\blein\s+clj-kondo\b|-[MX]:clj-kondo\b")
KONDO_FAILS = pattern(
    "clj-kondo failing on warnings",
    rf"(?:{_KONDO}|\blein\s+clj-kondo\b|-[MX]:clj-kondo\b)(?![^\n]*--fail-level\s+error)",
)
WARN_ON_REFLECTION = pattern(
    "*warn-on-reflection*",
    r"\*warn-on-reflection\*\s+true\b|\(set!\s+\*warn-on-reflection\*\s+true\)|\*warn-on-reflection\*=true",
)
CLOJURE_SETTINGS = requirement_reader(
    "Clojure build settings", (DEPS_EDN, PROJECT_CLJ, "*.clj", "*.cljc"), (required(WARN_ON_REFLECTION),)
)
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=CLOJURE,
    requirements=always(required(CLJ_KONDO, in_files=False), required(WARN_ON_REFLECTION)),
    reads=(CLOJURE_SETTINGS.name,),
    words=Wording(
        kind="Clojure lints",
        searched="CI configuration, the build files and the sources",
        hint="run clj-kondo --lint src test in CI and set *warn-on-reflection* (:global-vars in project.clj, or "
        "(set! *warn-on-reflection* true) in the namespaces)",
    ),
)
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=CLOJURE,
    requirements=always(required(KONDO_FAILS, in_files=False)),
    any_one=True,
    words=Wording(
        kind="warnings as errors",
        hint="run clj-kondo in CI without --fail-level error, so that a warning fails the job (its default)",
    ),
)

CLJ_KONDO_SETTINGS = file_reader("clj-kondo", (".clj-kondo/config.edn",))
CLJ_KONDO_ANALYZER = analyzer(
    name="clj-kondo",
    languages=CLOJURE,
    how="clj-kondo --lint src test",
    analyses=when(lambda command: CLJ_KONDO.regex.search(" ".join(resolved(command))) is not None, analysed),
    rules=defined_by(files=(CLJ_KONDO_SETTINGS.name,)),
)

# semgrep reads Clojure; CodeQL and GitLab SAST do not.
SECURITY_SCANNERS = multi_language_scanners(CLOJURE)

# nvd-clojure and clj-watson audit the dependencies.
_NVD_ALIAS = re.compile(r"^nvd(?:-clojure)?$")
DEPENDENCY_AUDITORS = (
    auditor(
        name="nvd-clojure",
        languages=CLOJURE,
        how="clojure -M:nvd (or lein nvd check)",
        audits=lambda command, _facts: (
            audited() if starts(("lein", "nvd"))(command) or _alias_matches(command, _NVD_ALIAS) else None
        ),
    ),
    auditor(
        name="clj-watson",
        languages=CLOJURE,
        how="clj-watson scan -p deps.edn",
        audits=when(starts(("clj-watson",)), audited),
    ),
)


# --- Outputs --------------------------------------------------------------------------------------------------------


def _directory(name: str, *, written_by: frozenset[str]) -> BuildOutput:
    """A top-level directory written by the build systems `written_by` (none: any)."""
    return directory_output(name, languages=CLOJURE, build_systems=written_by, rooted=True)


CLASSPATH_CACHE = _directory(".cpcache", written_by=frozenset({CLOJURE_CLI.name}))
TARGET_DIRECTORY = _directory("target", written_by=frozenset({CLOJURE_CLI.name, LEININGEN.name}))
SHADOW_CACHE = _directory(".shadow-cljs", written_by=frozenset({SHADOW_CLJS.name}))
# The REPL's port file, both tied to the build systems and for plain sources (a tied output hides language-wide ones).
NREPL_PORT, NREPL_PORT_OF_SOURCES = (
    BuildOutput(
        languages=CLOJURE,
        build_systems=tied,
        name="the .nrepl-port file",
        globs=ignored_at_top_level(r"\.nrepl-port"),
        paths=(".nrepl-port",),
        hint="consider ignoring .nrepl-port",
        artifacts=(".nrepl-port",),
    )
    for tied in (BUILD_SYSTEMS, frozenset())
)


# --- Recognition and toolchains -------------------------------------------------------------------------------------

# Clojure runs on the JVM profile's JDK; its version is a dependency, not a CI toolchain.
CLOJURE_ECOSYSTEM = Ecosystem(
    label="Clojure",
    links={"Clojure": "https://clojure.org/"},
    languages=CLOJURE,
    build_systems=(CLOJURE_CLI, LEININGEN, BABASHKA, SHADOW_CLJS),
    source_suffixes={".clj": "Clojure", ".cljs": "Clojure", ".cljc": "Clojure"},
    # EDN files have no language; Babashka scripts are Clojure.
    ambiguous_suffixes={".edn": None, ".bb": "Clojure"},
    toolchain=toolchain_patterns(
        "Clojure",
        programs=(
            *("clojure", "clj", "lein", "kaocha", "clj-kondo", "cljfmt", "cljstyle", "zprint", "shadow-cljs"),
            "clj-watson",
            *subcommands("bb", "test", "run", "tasks", "task"),
        ),
        setup=("clojure",),
    ),
)


def _clojure_platforms(job: Job) -> frozenset[str]:
    """A Clojure job's JDKs, else its Clojure toolchain."""
    return toolchain_versions(job.toolchains, "JDK") or toolchain_versions(job.toolchains, "Clojure")


JDK_VERSIONS_FOR_CLOJURE = ToolchainAxis(languages=CLOJURE, noun="JDK version", of_job=_clojure_platforms)
