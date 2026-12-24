"""Go: built with Go modules, judged by the Go versions CI runs and the go tool's own test, vet and format commands."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace

from project_validator.build_systems.model import standalone_package
from project_validator.core import Context, Detail
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands, toolchain_patterns
from project_validator.facts import Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, positional, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, reported
from project_validator.facts.dependencies import Dependencies, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action, CommandExpander, Expansion, Launched
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.fuzzing import FuzzTargets, PropertyTests, fuzzed, fuzzer
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.mutation import incremental_when, mutated, mutation_tool
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.practices import (
    Place,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    required,
    requirement_reader,
)
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, json_settings, toml_settings, yaml_settings
from project_validator.facts.shell import split_words
from project_validator.facts.suppressions import Marker
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import (
    BY_SETTINGS,
    FOLDER_REGEX,
    REGEX,
    Definition,
    Run,
    Scoping,
    all_of,
    defined_by,
    either,
    owner,
    starts,
    unless_off,
    when,
    with_option,
)
from project_validator.facts.versions import declared_version_reader
from project_validator.text import pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

_USE = re.compile(r"^\s*(?:use\s+)?(?:\(\s*)?(\.{1,2}/[^\s)]*|\.)\s*\)?\s*$", re.MULTILINE)


def _go_work_members(text: str) -> tuple[str, ...]:
    """The modules a go.work file uses (`use ./api`, or a `use (...)` block)."""
    if not re.search(r"^\s*use\b", text, re.MULTILINE):
        return ()
    return tuple(match[1] for match in _USE.finditer(text) if match[1] != ".")


GO_LANGUAGE = frozenset({"Go"})
GO_MODULES = BuildSystem(
    name="Go modules",
    files=("go.mod", "go.sum", "go.work", "go.work.sum"),
    languages=GO_LANGUAGE,
    members=_go_work_members,
    standalone=standalone_package,
)

GOLANGCI_CONFIG_FILES = (".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json")
RUNS_GOLANGCI_LINT = r"\bgolangci-lint\b(?!\s+fmt)|\bgolangci/golangci-lint-action\b"


# gofmt and its kin list files they would change (`-l`, `-d`), which CI fails on, or rewrite them (`-w`).
_GOFMT_STYLE = (("gofmt",), ("gofumpt",), ("goimports",))

_GO_RUN_VALUES = frozenset({"-C", "-exec", "-tags", "-ldflags", "-gcflags", "-mod", "-modfile", "-o", "-p"})


def _go_run(command: Command, _context: Context) -> list[Expansion] | None:
    """`go run <package>[@version]` and `go tool <name>` run the program named by the package's last element; a
    local package is the project's own code."""
    argv = resolved(command)
    if not starts_with(argv, ("go", "run"), ("go", "tool")):
        return None
    words, _ = positional(argv[1:], _GO_RUN_VALUES)
    if not words or words[0].startswith((".", "/")) or words[0].endswith(".go"):
        return []
    name = words[0].partition("@")[0].rstrip("/").rsplit("/", 1)[-1]
    return [Launched(argv=(name, *argv[argv.index(words[0]) + 1 :]))]


GO_RUN = CommandExpander(name="go run and go tool", expand=_go_run)


# Formatters golangci-lint can enable (`formatters.enable` in v2, `linters.enable` in v1).
_GOFMT_FORMATTERS = frozenset({"gofmt", "gofumpt", "goimports", "gci", "golines", "swaggo"})


def _read_golangci(path: str, text: str) -> Iterator[Fact]:
    if path.endswith(".json"):
        return json_settings("golangci-lint", path, text)
    if path.endswith(".toml"):
        return toml_settings("golangci-lint", path, text)
    return yaml_settings("golangci-lint", path, text)


GOLANGCI_SETTINGS = SettingsReader(name="golangci-lint", files=GOLANGCI_CONFIG_FILES, read=_read_golangci)
# Regex paths where golangci-lint drops all findings, for files and for folders, across its versions.
GOLANGCI_SCOPE = Scoping(
    tools=("golangci-lint",),
    settings="golangci-lint",
    excludes=("linters.exclusions.paths", "issues.exclude-files", "run.skip-files"),
    how=REGEX,
)
GOLANGCI_FOLDERS = Scoping(
    tools=("golangci-lint",),
    settings="golangci-lint",
    excludes=("issues.exclude-dirs", "run.skip-dirs"),
    how=FOLDER_REGEX,
)


def _golangci_formatters(command: Command, facts: Facts) -> Run | None:
    """`golangci-lint run` with formatters enabled, which fails on what they would change."""
    argv = resolved(command)
    if not starts_with(argv, ("golangci-lint", "run")):
        return None
    read = [
        setting
        for setting in facts.settings("golangci-lint")
        if setting.key in ("formatters.enable", "linters.enable")
        and isinstance(setting.value, tuple)
        and _GOFMT_FORMATTERS & set(map(str, setting.value))
    ]
    return formatted(command, facts, checks=True, read=read) if read else None


GOLANGCI_LINT_ACTION = Action(
    name="golangci/golangci-lint-action",
    runs=lambda inputs: (("golangci-lint", "run", *split_words(inputs.get("args", ""))),),
)
# dominikh/staticcheck-action runs staticcheck over the module.
STATICCHECK_ACTION = Action(name="dominikh/staticcheck-action", runs=lambda inputs: (("staticcheck", "./..."),))

GOFMT = format_tool(
    name="gofmt",
    languages=GO_LANGUAGE,
    can={Enforcement.CHECK: 'test -z "$(gofmt -l .)"', Enforcement.APPLY: "gofmt -w ."},
    formats=either(
        flagged(*_GOFMT_STYLE, checks=("-l", "-d"), applies=("-w",)),
        flagged(("go", "fmt"), checks=()),
        flagged(("golangci-lint", "fmt"), checks=("--diff", "-d")),
        _golangci_formatters,
    ),
    style=defined_by(),
    reads=("golangci-lint",),
)

# The go tool measures statement coverage only.
_COVER = ("-cover", "-coverprofile", "-covermode", "-coverpkg")
# `go test`, and richgo, which only colours its output.
_GO_TEST = (("go", "test"), ("richgo", "test"))


def _go_cover(command: Command, _: Facts) -> Run | None:
    """`go test -cover` or `go build -cover`: statement (and so line) coverage only."""
    argv = resolved(command)
    if not starts_with(argv, *_GO_TEST, ("go", "build")) or not has_option(argv, *_COVER):
        return None
    return reported(Granularity.LINE, Granularity.STATEMENT)


GO_COVER = coverage_tool(
    name="go test -cover",
    languages=GO_LANGUAGE,
    can={Granularity.LINE: "go test -cover", Granularity.STATEMENT: "go test -cover"},
    measures=_go_cover,
)

# A *_test.go file outside testdata/, which the go tool ignores.
_GO_TEST_FILE = re.compile(r"^(?!(?:.*/)?testdata/).*_test\.go$")

GO_TEST_FILES = TestFiles(
    name="Test functions in *_test.go files",
    languages=GO_LANGUAGE,
    path=_GO_TEST_FILE,
    contains=re.compile(r"^func\s+(?:Test|Fuzz|Example)\w*\s*\(", re.MULTILINE),
)

GO_FUZZ_TARGETS = FuzzTargets(
    name="Fuzz functions (func FuzzXxx(f *testing.F))",
    languages=GO_LANGUAGE,
    path=_GO_TEST_FILE,
    contains=re.compile(r"^func\s+Fuzz\w*\s*\(\w+\s+\*testing\.F\)", re.MULTILINE),
)
GO_PROPERTY_TESTS = PropertyTests(
    name="rapid and gopter tests",
    languages=GO_LANGUAGE,
    path=_GO_TEST_FILE,
    contains=re.compile(r"pgregory\.net/rapid|leanovate/gopter"),
)
GO_FUZZ = fuzzer(
    name="go test -fuzz",
    languages=GO_LANGUAGE,
    how="go test -fuzz=Fuzz -fuzztime=30s",
    runs=when(all_of(starts(("go", "test")), with_option("-fuzz")), fuzzed),
    targets=(GO_FUZZ_TARGETS,),
)


GO_TEST = test_runner(
    name="go test",
    languages=GO_LANGUAGE,
    how="go test",
    runs=when(starts(*_GO_TEST, ("gotestsum",)), tested),
    tests=tests_of(GO_TEST_FILES.name),
)


# Go has no compiler warnings; go vet and staticcheck stand in (golangci-lint runs both by default).
# Each: name, regex when run alone, golangci-lint's name for it.
GO_LINTS = (("go vet", r"\bgo\s+vet\b", "govet"), ("staticcheck", r"\bstaticcheck\b", "staticcheck"))


def _golangci_runs(linter: str, facts: Facts) -> bool:
    """Whether golangci-lint runs default `linter`: not disabled, and defaults not turned off without re-enabling it."""
    found = facts.settings("golangci-lint")
    if any(setting.key == "linters.disable" and _names(setting, linter) for setting in found):
        return False
    defaults_off = any(
        (setting.key == "linters.disable-all" and setting.value is True)
        or (setting.key == "linters.default" and setting.value == "none")
        for setting in found
    )
    return not defaults_off or bool(_golangci_enables(linter)(facts))


def _lint_requirements(facts: Facts, _compiler: str | None) -> tuple[Requirement, ...]:
    """go vet and staticcheck, run alone or by golangci-lint."""
    found = []
    for name, alone, linter in GO_LINTS:
        by_golangci = _golangci_runs(linter, facts)
        runs = pattern(name, rf"{alone}|{RUNS_GOLANGCI_LINT}" if by_golangci else alone)
        found.append(required(runs, in_files=False, tools=("golangci-lint",) if by_golangci else ()))
    return tuple(found)


# The tools whose runs say what a `go test` command reaches.
_GO_TEST_TOOLS = ("go test", "go test -cover")
# The race detector is Go's ThreadSanitizer; -asan and -msan use the C sanitizers for cgo.
GO_SANITIZERS = (
    pattern("go test -race", r"\b(?:(?:rich)?go\s+test|gotestsum)\b[^\n]*\s-race\b"),
    pattern("go test -asan", r"\b(?:(?:rich)?go\s+test|gotestsum)\b[^\n]*\s-asan\b"),
    pattern("go test -msan", r"\b(?:(?:rich)?go\s+test|gotestsum)\b[^\n]*\s-msan\b"),
)
# A cgo import: `import "C"`, alone or in an import block.
_CGO_IMPORT = re.compile(r'^\s*(?:import\s+)?"C"\s*(?://[^\n]*)?$', re.MULTILINE)


def _read_cgo(context: Context) -> Iterator[Fact]:
    """The Go files that import "C": cgo code, whose C the race detector does not check."""
    project = context.project
    for path in project.files():
        if path.endswith(".go") and _CGO_IMPORT.search(project.read_text(path)):
            yield Setting(origin=Origin(path=path), tool="cgo", key="import C", value=True)


CGO = SettingsReader(name="cgo", files=("go.mod",), read_project=_read_cgo)


def cgo(facts: Facts, at: Place | None) -> bool:
    """Whether the unit (any, when `at` is None) has cgo code."""
    units = facts.once(_cgo_units)
    return bool(units) if at is None else at[1] in units


def _cgo_units(facts: Facts) -> frozenset[str]:
    """The units whose own Go code has cgo: not vendored, example or test data code."""
    from project_validator.facts.structure import SourceFile, Unit  # structure imports the ecosystems

    units = tuple(unit.directory for unit in facts.of(Unit))
    product = {source.origin.path for source in facts.where(SourceFile, role="product")}
    paths = (setting.origin.path for setting in facts.where(Setting, tool="cgo") if setting.origin.path in product)
    return frozenset(owner(posixpath.dirname(path), units) for path in paths)


def _nowhere(_facts: Facts, _at: Place | None) -> bool:
    return False


# docs/rules.md section 2: any one is the core; the rest is -race, plus -asan where there is cgo code.
_RACE, _ASAN, _MSAN = (required(found, in_files=False, reached_by=_GO_TEST_TOOLS) for found in GO_SANITIZERS)
SANITIZERS = Practice(
    name=PracticeName.SANITIZERS,
    languages=GO_LANGUAGE,
    requirements=always(_RACE, replace(_ASAN, asked=cgo), replace(_MSAN, asked=_nowhere)),
    words=Wording(
        kind="sanitizers",
        hint="run go test -race (the race detector) in CI, and go test -asan where there is cgo code",
        passed="sanitizers run in CI: {found}",
        failed="no sanitizer runs in CI; run go test -race",
        question="whether the race detector runs in CI",
    ),
)
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=GO_LANGUAGE,
    requirements=_lint_requirements,
    words=Wording(
        kind="Go linters",
        hint="run go vet and staticcheck (golangci-lint runs both) in CI",
    ),
)


def _golangci_enables(linter: str) -> Callable[[Facts], list[Setting]]:
    """The golangci-lint settings that enable `linter` (by name or all); none if `linters.disable` names it."""

    def enabled(facts: Facts) -> list[Setting]:
        found = facts.settings("golangci-lint")
        if any(setting.key == "linters.disable" and _names(setting, linter) for setting in found):
            return []
        return [
            setting
            for setting in found
            if (setting.key == "linters.enable" and _names(setting, linter))
            or (setting.key == "linters.enable-all" and setting.value is True)
            or (setting.key == "linters.default" and setting.value == "all")
        ]

    return enabled


def _names(setting: Setting, linter: str) -> bool:
    return isinstance(setting.value, tuple) and linter in setting.value


def _golangci_gosec(command: Command, facts: Facts) -> Run | None:
    """`golangci-lint run` with gosec enabled."""
    if not starts(("golangci-lint", "run"))(command):
        return None
    read = _golangci_enables("gosec")(facts)
    return scanned(read=read) if read and not _excluded_everywhere("gosec", facts) else None


# golangci-lint finding exclusions (v1 and v2 keys).
_EXCLUSIONS = ("issues.exclude-rules", "linters.exclusions.rules")


def _excluded_everywhere(linter: str, facts: Facts) -> bool:
    """Whether an exclusion rule drops all of `linter`'s findings: no filter but a path every Go source matches."""
    from project_validator.facts.structure import SourceFile  # structure imports the profiles

    sources = [source.path for source in facts.of(SourceFile) if source.language in GO_LANGUAGE]
    for setting in facts.settings("golangci-lint"):
        rules = setting.value if setting.key in _EXCLUSIONS and isinstance(setting.value, tuple) else ()
        for rule in rules:
            if isinstance(rule, Mapping) and _drops_all(rule, linter, sources):
                return True
    return False


def _drops_all(rule: Mapping[str, object], linter: str, sources: list[str]) -> bool:
    linters, path = rule.get("linters"), rule.get("path")
    if not isinstance(linters, list) or linter not in linters or set(rule) - {"linters", "path"}:
        return False
    try:
        return path is None or all(re.search(str(path), source) for source in sources)
    except re.error:
        return False


SECURITY_SCANNERS = (
    scanner(name="gosec", languages=GO_LANGUAGE, how="gosec ./...", scans=when(starts(("gosec",)), scanned)),
    scanner(
        name="golangci-lint's gosec",
        languages=GO_LANGUAGE,
        how="gosec enabled in .golangci.yml",
        scans=_golangci_gosec,
        reads=("golangci-lint",),
    ),
    *multi_language_scanners(GO_LANGUAGE),
)
GOSEC_ACTION = Action(
    name="securego/gosec", runs=lambda inputs: (("gosec", *split_words(inputs.get("args", "./..."))),)
)

AUDITORS = (
    auditor(
        name="govulncheck",
        languages=GO_LANGUAGE,
        how="govulncheck ./...",
        audits=when(starts(("govulncheck",)), audited),
    ),
    *multi_ecosystem_audits(GO_LANGUAGE),
)
GOVULNCHECK_ACTION = Action(name="golang/govulncheck-action", runs=lambda _inputs: (("govulncheck", "./..."),))

MAIN_PACKAGE = re.compile(r"^package\s+main\b", re.MULTILINE)
PIE = pattern("-buildmode=pie", r"-buildmode[=\s]+pie\b|\bbuildmode:\s*[\"']?pie\b")
BUILD_SETTINGS_FILES = ("Makefile", "GNUmakefile", "makefile", "justfile", ".goreleaser.yml", ".goreleaser.yaml")


def _read_programs(context: Context) -> Iterator[Fact]:
    """Whether a non-test `package main` is built: a library has no binary to harden."""
    project = context.project
    sources = (path for path in project.files() if path.endswith(".go") and not path.endswith("_test.go"))
    program = next((path for path in sources if MAIN_PACKAGE.search(project.read_text(path))), None)
    if program is not None:
        yield Setting(origin=Origin(path=program), tool="Go programs", key="main", value=True)


GO_PROGRAMS = SettingsReader(name="Go programs", files=("go.mod",), read_project=_read_programs)


def _no_program(facts: Facts) -> str | None:
    if facts.where(Setting, tool="Go programs"):
        return None
    return "no Go program (package main) is built; a library has no binary"


_PIE = required(PIE)
GO_BUILD_SETTINGS = requirement_reader("Go build settings", BUILD_SETTINGS_FILES, (_PIE,))
# Go is memory safe; hardening adds a position-independent executable for ASLR, default on Windows and macOS only.
HARDENING = Practice(
    name=PracticeName.HARDENING,
    languages=GO_LANGUAGE,
    requirements=always(_PIE),
    reads=(GO_BUILD_SETTINGS.name,),
    skipped=_no_program,
    words=Wording(
        kind="hardening options",
        hint="build them with -buildmode=pie (GOFLAGS=-buildmode=pie, or buildmode: pie in .goreleaser.yaml); "
        "it is the default on Windows and macOS but not on Linux",
        failed="Go programs are not built as position-independent executables",
    ),
)


def _no_linter(_command: Command, facts: Facts) -> str:
    """Why golangci-lint runs no linter: defaults off and none enabled (upstream #477); else ""."""
    found = facts.settings("golangci-lint")
    off = next(
        (
            setting
            for setting in found
            if (setting.key == "linters.disable-all" and setting.value is True)
            or (setting.key == "linters.default" and setting.value == "none")
        ),
        None,
    )
    enables = any(
        setting.key in ("linters.enable", "linters.enable-all") and setting.value not in ((), False, None)
        for setting in found
    )
    if off is None or enables:
        return ""
    return Detail.at(f"{BY_SETTINGS}enable no linter: {off.path} {off.key}: {off.value}", off.origin)


def _more_linters(facts: Facts) -> Iterator[str]:
    """The golangci-lint configurations that enable linters beyond its defaults."""
    enabling = {"linters.enable", "linters.enable-all"}
    for setting in facts.settings("golangci-lint"):
        more = setting.value not in ((), False, None) if setting.key in enabling else setting.value == "all"
        if setting.key in (*enabling, "linters.default") and more:
            yield setting.path


_golangci_lint = when(starts(("golangci-lint", "run")), analysed)


# go vet and staticcheck count as both warnings and static analysis (upstream #248).
GOLANGCI_LINT = analyzer(
    name="golangci-lint",
    languages=GO_LANGUAGE,
    how="golangci-lint run (its defaults run go vet and staticcheck; a .golangci.yml may enable more)",
    analyses=unless_off(_golangci_lint, _no_linter),
    rules=Definition(found=_more_linters, default=True),
    reads=("golangci-lint",),
)
GO_LINT_ANALYZERS = tuple(
    analyzer(
        name=name, languages=GO_LANGUAGE, how=f"{name} ./...", analyses=when(starts(tuple(name.split())), analysed)
    )
    for name, _, _ in GO_LINTS
)
FUNLEN = limiter(
    name="golangci-lint's funlen",
    languages=GO_LANGUAGE,
    how="golangci-lint with funlen enabled in .golangci.yml",
    runs=_golangci_lint,
    # funlen's defaults: 60 lines, 40 statements.
    rule=Rule(
        describe="funlen enabled in .golangci.yml",
        enabled=_golangci_enables("funlen"),
        unlimited=unlimited("golangci-lint", {"funlen.lines": 60, "funlen.statements": 40}),
    ),
    reads=("golangci-lint",),
)
FUNCTION_LENGTH_LIMITERS = (FUNLEN, *function_length_limiters(GO_LANGUAGE))


GREMLINS_SETTINGS = SettingsReader(
    name="gremlins", files=(".gremlins.yaml",), read=lambda path, text: yaml_settings("gremlins", path, text)
)


# `gremlins unleash --diff` mutates only changes since a branch.
_GREMLINS = incremental_when("gremlins", "unleash", options=("--diff",))


GREMLINS = mutation_tool(
    name="gremlins",
    languages=GO_LANGUAGE,
    how="gremlins unleash",
    runs=_GREMLINS,
    defined=defined_by(files=(GREMLINS_SETTINGS.name,)),
    incremental_how="gremlins unleash --diff <branch>",
)
GO_MUTESTING = mutation_tool(
    name="go-mutesting",
    languages=GO_LANGUAGE,
    how="go-mutesting ./...",
    runs=when(starts(("go-mutesting",)), mutated),
)

REQUIRE = re.compile(r"^\s*require\b", re.MULTILINE)

# A requirement: module, version, and an optional `// indirect`.
_REQUIREMENT = re.compile(r"(?P<module>\S+)\s+v\S+(?P<indirect>\s*//\s*indirect)?")


def _go_requirements(_path: str, text: str) -> Dependencies:
    """The modules go.mod requires directly; Go has no separate development dependencies."""
    found, block = [], ""
    for line in text.splitlines():
        words = line.strip()
        if block and words.startswith(")"):
            block = ""
            continue
        keyword, _, rest = words.partition(" ")
        if not block and rest.strip() == "(":
            block = keyword
            continue
        requirement = words if block == "require" else rest if keyword == "require" and not block else ""
        if (match := _REQUIREMENT.match(requirement.strip())) and not match["indirect"]:
            found.append(match["module"])
    return found, []


GO_MOD = manifest_reader(
    name="Go module requirements",
    manager="Go modules",
    files=("go.mod",),
    declares=lambda _path, text: bool(REQUIRE.search(text)),
    lists=_go_requirements,
)
GO_SUM = lockfile_reader(manager="Go modules", files=("go.sum",))
GO_MODULES_MANAGER = PackageManager(
    name="Go modules",
    languages=GO_LANGUAGE,
    lock_hint="commit go.sum, which holds the checksum of every module go.mod requires",
    vendor_outputs=("vendor/modules.txt",),
)


BUILD_OUTPUTS = BuildOutput(
    languages=GO_LANGUAGE,
    name="Go test binaries and coverage profiles",
    globs=ignored_at_top_level(r"\*\.test|\*\.out|bin"),
    paths=(*directories("bin"), "app.test", "coverage.out"),
    hint="consider ignoring *.test and *.out (and bin/ if binaries are built there)",
    artifacts=("*.test", "*.out", "/bin/"),
)

_GO_VERSION = r"(\d+\.\d+(?:\.\d+|\.x)?|stable|oldstable)"

GO = Ecosystem(
    label="Go",
    links={"Go": "https://go.dev/"},
    languages=GO_LANGUAGE,
    build_systems=(GO_MODULES,),
    source_suffixes={".go": "Go"},
    toolchain=toolchain_patterns(
        "Go",
        version=_GO_VERSION,
        inputs=("go-version",),
        images=("golang",),
        image_version=r"(\d+\.\d+)",
        programs=subcommands("go", "build", "test", "vet", "run", "mod", "install", "generate"),
        setup=("go",),
    ),
)

GO_VERSIONS = versions_axis("Go version", "Go", GO_LANGUAGE)
NOLINT_GO = Marker(
    tool="golangci-lint",
    languages=GO_LANGUAGE,
    pattern=re.compile(r"//\s*nolint(?::(?P<codes>[\w,-]+))?(?P<reason>[^\n]*)"),
)

_GO_DIRECTIVE = re.compile(r"^go\s+(?P<version>\S+)", re.MULTILINE)
_TOOLCHAIN_DIRECTIVE = re.compile(r"^toolchain\s+go(?P<version>\S+)", re.MULTILINE)


def _go_mod_versions(text: str) -> Iterator[tuple[str, bool]]:
    """go.mod's `go` directive (minimum Go) and `toolchain` (the pinned one)."""
    if found := _GO_DIRECTIVE.search(text):
        yield found["version"], False
    if found := _TOOLCHAIN_DIRECTIVE.search(text):
        yield found["version"], True


GO_VERSION = declared_version_reader(name="go.mod go", files=("go.mod",), language="Go", declares=_go_mod_versions)
