"""Julia: `Project.toml` packages, judged by the Julia versions CI runs and the Julia code it runs on the package.

`julia_code` reads `julia -e`, `shell: julia {0}` steps and julia-actions alike.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from emptyproof.core import Context
from emptyproof.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from emptyproof.facts import Command, Fact, Facts, Origin, Setting, resolved
from emptyproof.facts.analysis import Strictness, type_checked, type_checker
from emptyproof.facts.arguments import has_option, option_values, program
from emptyproof.facts.axes import versions_axis
from emptyproof.facts.coverage import Granularity, coverage_tool, measured
from emptyproof.facts.dependencies import Locked, PackageManager, lockfile_reader, manifest_reader
from emptyproof.facts.expansion import Action, CommandExpander, Expansion, Invocation
from emptyproof.facts.formatting import Enforcement, flagged, format_tool, formatted
from emptyproof.facts.manifests import Unreadable, load_toml, read_toml, table_at
from emptyproof.facts.outputs import BuildOutput, ignored_at_top_level
from emptyproof.facts.practices import Practice, PracticeName, Wording, always, required, requirement_reader
from emptyproof.facts.settings import SettingsReader, matched_settings, toml_settings
from emptyproof.facts.shell import command_line, split_words
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, Scoping, defined_by, either
from emptyproof.text import pattern
from emptyproof.tools.scanners import multi_language_scanners

JULIA = frozenset({"Julia"})
PROJECT_FILES = ("Project.toml", "JuliaProject.toml")
_PACKAGE_FIELDS = re.compile(r"^(?:name|uuid)\s*=|^\[deps\]", re.MULTILINE)


def _project_languages(_path: str, text: str) -> frozenset[str]:
    """Julia if a `Project.toml` names a package or dependencies."""
    return JULIA if _PACKAGE_FIELDS.search(text) else frozenset()


PKG = BuildSystem(name="Pkg", files=PROJECT_FILES, declared_languages=_project_languages)
TEST_FILES = ("runtests.jl", "test/*.jl")


def julia_code(command: Command) -> str:
    """The Julia code a `julia` command runs: its `-e` expressions, or its script (text or path); else ""."""
    argv = resolved(command)
    if program(argv) != "julia":
        return ""
    expressions = option_values(argv, "-e", "-E", "--eval")
    return "\n".join(expressions or [word for word in argv[1:] if not word.startswith("-")])


# Julia runs backtick commands: ``run(`npm run test`)``. A JLL package wraps a program: `using biome_jll` then
# ``run(`$(biome_jll.biome()) check`)`` runs Biome.
_RUN = re.compile(r"\b(?:run|success|read)\(\s*(?:ignorestatus\(\s*)?`([^`$]+)`")
_JLL_COMMAND = re.compile(r"`\$\(\s*(?:(\w+)_jll\.)?(\w+)\(\)\s*\)([^`]*)`")
_USING_JLL = re.compile(r"\b(?:using|import)\s+(\w+)_jll\b")


def _julia_commands(command: Command, _context: Context) -> list[Expansion] | None:
    """The commands a `julia` command's code runs, including programs of the JLL packages it uses."""
    code = julia_code(command)
    wrapped = set(_USING_JLL.findall(code))
    runs = [split_words(text) for text in _RUN.findall(code)]
    runs += [
        (name, *split_words(rest))
        for package, name, rest in _JLL_COMMAND.findall(code)
        if (package or name) in wrapped and (not package or package == name)
    ]
    # Each gets its own origin, so it is not taken for the command running itself.
    place = command.origin
    found: list[Expansion] = [
        Invocation(
            argv=argv,
            line=f"`{command_line(argv)}` in the Julia code",
            origin=Origin(path=place.path, at=(*place.at, "julia", index)),
        )
        for index, argv in enumerate(runs)
    ]
    return found or None


JULIA_COMMANDS = CommandExpander(name="commands Julia code runs", expand=_julia_commands)


# --- Tests, coverage and what the tests run ------------------------------------------------------------------------

JULIA_TEST_FILES = TestFiles(
    name="@test and @testset in test/runtests.jl",
    languages=JULIA,
    path=re.compile(r"(?:^|/)test/.+\.jl$"),
    contains=re.compile(r"@test(?:set|_throws|_broken|_logs)?\b"),
)
_RUNS_TESTS = re.compile(r"\bPkg\.test\s*\(|\bruntests\.jl\b")


def _runs_tests(command: Command) -> bool:
    return _RUNS_TESTS.search(julia_code(command)) is not None


PKG_TEST = test_runner(
    name="Pkg.test",
    languages=JULIA,
    how="Pkg.test() (julia-actions/julia-runtest)",
    runs=lambda command, _facts: tested() if _runs_tests(command) else None,
    tests=tests_of(JULIA_TEST_FILES.name),
)


def _runtest(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """julia-runtest runs `Pkg.test()`, with coverage and `depwarn` (`yes`) by default."""
    coverage = ("--code-coverage=user",) if inputs.get("coverage", "true").lower() != "false" else ()
    depwarn = f"--depwarn={inputs.get('depwarn', 'yes')}"
    return (("julia", "--color=yes", depwarn, *coverage, "-e", "using Pkg; Pkg.test()"),)


JULIA_RUNTEST = Action(name="julia-actions/julia-runtest", runs=_runtest)
# Coverage.jl's process_folder over the tests' .cov files.
JULIA_PROCESSCOVERAGE = Action(
    name="julia-actions/julia-processcoverage",
    runs=lambda _inputs: (("julia", "-e", "using CoverageTools; process_folder()"),),
)
_COVERAGE_CODE = re.compile(r"\bcoverage\s*=\s*true\b|\bprocess_folder\s*\(|\bCoverage\.(?:process_folder|submit)\b")


def _coverage(command: Command, _facts: Facts) -> Run | None:
    """Julia line coverage: `--code-coverage`, `Pkg.test(coverage=true)`, or Coverage.jl."""
    argv = resolved(command)
    if program(argv) != "julia":
        return None
    counted = has_option(argv, "--code-coverage") or _COVERAGE_CODE.search(julia_code(command)) is not None
    return measured(Granularity.LINE) if counted else None


CODE_COVERAGE = coverage_tool(
    name="julia --code-coverage",
    languages=JULIA,
    can={Granularity.LINE: "julia --code-coverage (julia-actions/julia-runtest, then julia-processcoverage)"},
    measures=_coverage,
)

# A string, or a comment (`#= … =#`, or `#` to the line end).
_JULIA_TOKENS = re.compile(r'(?P<string>"""(?:\\.|.)*?"""|"(?:\\.|[^"\\])*")|(?P<comment>#=.*?=#|#[^\n]*)', re.DOTALL)
# Block openers, `end`, brackets (inside which `end` is an index and `for` a comprehension), and `if false`.
_BLOCKS = re.compile(
    r"\b(?P<dead>if\s+false)\b|\b(?:abstract|primitive)\s+type\b|\b(?P<open>if|for|while|function|begin|let|do|try"
    r"|module|baremodule|struct|quote|macro)\b|\b(?P<end>end)\b|(?P<bracket>[\[\](){}])"
)


def _dead_blocks(masked: str) -> list[tuple[int, int]]:
    """The spans of `if false` blocks, from `if` to `end`, in code with masked strings."""
    dead: list[tuple[int, int]] = []
    depth, brackets, start = 0, 0, None
    for match in _BLOCKS.finditer(masked):
        if match["bracket"]:
            brackets += 1 if match["bracket"] in "[({" else -1
        elif brackets > 0:
            continue  # `end` indexes, `for` makes a comprehension
        elif match["end"]:
            depth -= 1
            if start is not None and depth == start[1]:
                dead.append((start[0], match.end()))
                start = None
        else:
            if match["dead"] and start is None:
                start = (match.start(), depth)
            depth += 1
    return dead


def _julia_code(_path: str, text: str) -> str:
    """Julia code without comments or `if false` blocks, so dead mentions do not count (upstream #476)."""
    code = _JULIA_TOKENS.sub(lambda match: "" if match.lastgroup == "comment" else match[0], text)
    masked = _JULIA_TOKENS.sub(lambda match: "_" * len(match[0]), code)
    for begin, end in reversed(_dead_blocks(masked)):
        code = code[:begin] + code[end:]
    return code


# Aqua.jl's package checks stand in for compiler warnings; JET.jl checks types. Both run inside the tests.
AQUA = pattern("Aqua.test_all", r"\bAqua\.test_(?:all|\w+)\s*\(")
JULIA_TEST_SETTINGS = requirement_reader("Julia tests", TEST_FILES, (required(AQUA),), code=_julia_code)

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=JULIA,
    requirements=always(required(AQUA)),
    reads=(JULIA_TEST_SETTINGS.name,),
    words=Wording(
        kind="Aqua.jl checks",
        searched="test/runtests.jl and CI configuration",
        hint="run Aqua.test_all(YourPackage) in test/runtests.jl",
    ),
)
# `--depwarn=error` (julia-runtest's `depwarn: error`) makes deprecation warnings errors.
DEPWARN_ERROR = pattern("--depwarn=error", r"\bdepwarn(?:=|:\s*)error\b")
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=JULIA,
    requirements=always(required(DEPWARN_ERROR, in_files=False)),
    any_one=True,
    words=Wording(
        kind="warnings as errors",
        hint="run the tests with --depwarn=error (julia-actions/julia-runtest: depwarn: error)",
    ),
)

_JET = re.compile(r"\bJET\.(?:test_package|report_package|test_call|report_call)\s*\(")


def _read_jet(path: str, text: str) -> Iterator[Setting]:
    return matched_settings("JET", path, _julia_code(path, text), {"test_package": (_JET, True)})


JET_SETTINGS = SettingsReader(name="JET", files=TEST_FILES, read=_read_jet)


def _jet(command: Command, facts: Facts) -> Run | None:
    """JET, when the tests call it and CI runs the tests."""
    configured = facts.where(Setting, tool="JET")
    return type_checked(strict=False, read=configured) if configured and _runs_tests(command) else None


JET = type_checker(
    name="JET.jl",
    languages=JULIA,
    can={Strictness.CHECKS: "JET.test_package(YourPackage) in test/runtests.jl"},
    checks=_jet,
    reads=("JET",),
)


# --- Formatting -----------------------------------------------------------------------------------------------------

JULIAFORMATTER_SETTINGS = SettingsReader(
    name="JuliaFormatter",
    files=(".JuliaFormatter.toml",),
    read=lambda path, text: toml_settings("JuliaFormatter", path, text),
)
# `ignore` excludes matching files and folders from JuliaFormatter (upstream #477).
JULIAFORMATTER_SCOPE = Scoping(tools=("JuliaFormatter",), settings="JuliaFormatter", excludes=("ignore",))
_FORMAT = re.compile(r"\bJuliaFormatter\b|\bformat(?:_file)?\s*\(")
# Fails on changes: `format(".") || exit(1)`, `@assert format(...)`, or `exit(1)` after a non-empty `git diff`.
_FAILS = re.compile(r"\|\|\s*exit\s*\(\s*1\s*\)|@assert\s+format|git diff[\s\S]*\bexit\s*\(\s*1\s*\)")


def _juliaformatter(command: Command, facts: Facts) -> Run | None:
    """JuliaFormatter rewrites; it checks when the script fails on a change (`format(".") || exit(1)`)."""
    code = julia_code(command)
    if not _FORMAT.search(code):
        return None
    return formatted(command, facts, checks=_FAILS.search(code) is not None)


# JuliaFormatter reads `.JuliaFormatter.toml`; Runic has no settings.
JULIAFORMATTER = format_tool(
    name="JuliaFormatter",
    languages=JULIA,
    can={
        Enforcement.CHECK: "julia -e 'using JuliaFormatter; format(\".\") || exit(1)' (julia-actions/julia-format)",
        Enforcement.APPLY: "julia -e 'using JuliaFormatter; format(\".\")'",
    },
    formats=_juliaformatter,
    style=defined_by(files=(JULIAFORMATTER_SETTINGS.name,)),
)
RUNIC = format_tool(
    name="Runic",
    languages=JULIA,
    can={Enforcement.CHECK: "runic --check . (fredrikekre/runic-action)", Enforcement.APPLY: "runic --inplace ."},
    formats=either(flagged(("runic",), checks=("--check",)), flagged(("julia", "-m", "Runic"), checks=("--check",))),
    style=defined_by(),
)
JULIA_FORMAT = Action(
    name="julia-actions/julia-format",
    runs=lambda inputs: (("julia", "-e", f'using JuliaFormatter; format("{inputs.get("paths", ".")}") || exit(1)'),),
)
RUNIC_ACTION = Action(
    name="fredrikekre/runic-action",
    runs=lambda inputs: (("runic", "--inplace" if inputs.get("format_files") == "true" else "--check", "."),),
)

# semgrep reads Julia; CodeQL and GitLab SAST do not.
SECURITY_SCANNERS = multi_language_scanners(JULIA)


# --- Outputs --------------------------------------------------------------------------------------------------------

COVERAGE_FILES = BuildOutput(
    languages=JULIA,
    name="the coverage files (*.jl.cov)",
    globs=ignored_at_top_level(r"\*\.jl\.cov|\*\.jl\.\*\.cov|\*\.cov"),
    paths=("src/Shop.jl.cov", "src/Shop.jl.1234.cov"),
    hint="consider ignoring *.jl.cov and *.jl.*.cov",
    artifacts=("*.cov",),
)
MEMORY_FILES = BuildOutput(
    languages=JULIA,
    name="the allocation files (*.jl.mem)",
    globs=ignored_at_top_level(r"\*\.jl\.mem|\*\.mem"),
    paths=("src/Shop.jl.mem",),
    hint="consider ignoring *.jl.mem",
    artifacts=("*.mem",),
)


# --- Recognition and toolchains -------------------------------------------------------------------------------------

# setup-julia's `version` (`1.10`, `^1.6`, `lts`, `nightly`), counted only after its `uses:` line; or a matrix key
# `julia-version` or `julia`.
_JULIA_VERSION = r"([~^]?\d+(?:\.\d+){0,2}|lts|pre|nightly|min)"

JULIA_ECOSYSTEM = Ecosystem(
    label="Julia",
    links={"Julia": "https://julialang.org/"},
    languages=JULIA,
    build_systems=(PKG,),
    source_suffixes={".jl": "Julia"},
    toolchain=toolchain_patterns(
        "Julia",
        version=_JULIA_VERSION,
        inputs=("julia-version",),
        images=("julia",),
        more=(
            rf"\buses: julia-actions/setup-julia@[^\n]*\n(?:(?!uses:)[^\n]*\n)*?version:\s*[\"']?{_JULIA_VERSION}\b",
            rf"\"julia(?:-version)?\":\s*\"{_JULIA_VERSION}\"",
            rf"\bjuliaup\s+(?:add|default)\s+{_JULIA_VERSION}\b",
        ),
        programs=("julia", "juliaup"),
        actions=("julia-actions/",),
        setup=("julia",),
    ),
)

JULIA_VERSIONS = versions_axis("Julia version", "Julia", JULIA)


# --- Dependencies: a package bounds each [deps] entry in [compat]; an environment pins them in Manifest.toml.


def _deps(project: Mapping[str, object]) -> tuple[Mapping[str, object], Mapping[str, object]]:
    return table_at(project, "deps"), table_at(project, "compat")


def _bounded(path: str, text: str) -> Iterator[Fact]:
    """A package Project.toml whose [compat] bounds every dependency counts as locked. Nothing when it does not
    parse: `PKG_DEPENDENCIES` reports it unknown."""
    project = read_toml(text)
    if isinstance(project, Unreadable):
        return
    deps, compat = _deps(project)
    if deps and "name" in project and set(deps) <= set(compat):
        yield Locked(origin=Origin(path=path), manager="Pkg")


PKG_DEPENDENCIES = manifest_reader(
    name="Pkg dependencies",
    manager="Pkg",
    files=PROJECT_FILES,
    declares=lambda _path, text: bool(_deps(load_toml(text))[0]),
)
PKG_COMPAT = SettingsReader(name="Pkg compat bounds", files=PROJECT_FILES, read=_bounded)
PKG_MANIFEST = lockfile_reader(manager="Pkg", files=("Manifest.toml", "JuliaManifest.toml"))
PKG_MANAGER = PackageManager(
    name="Pkg",
    languages=JULIA,
    lock_hint="bound each dependency in Project.toml's [compat] (an environment: commit Manifest.toml)",
)
