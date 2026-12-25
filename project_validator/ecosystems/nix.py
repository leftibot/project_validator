"""Nix flakes and expressions: the checks CI builds, the formatter it runs (nixfmt, alejandra, `nix fmt`), the
statix and deadnix lints, the systems it builds for (the platform axis), and ignoring `result` symlinks. Commands nix
runs in turn (`nix develop -c pytest`) are followed. `flake.lock` as a dependency rule waits for #24."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from project_validator.core import Context, Project
from project_validator.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from project_validator.facts import Command, Facts, Origin, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import after_separator, program, starts_with
from project_validator.facts.axes import ToolchainAxis, toolchain_versions
from project_validator.facts.expansion import CommandExpander, Expansion, Invocation, Launched, joined
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.jobs import Job
from project_validator.facts.manifests import Unreadable, nested, read_toml
from project_validator.facts.outputs import BuildOutput, ignored_at_top_level
from project_validator.facts.practices import Practice, PracticeName, Requirement, Wording, always
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by, starts, when

NIX_LANGUAGE = "Nix"
NIX = frozenset({NIX_LANGUAGE})

FLAKE = BuildSystem(name="Nix flake", files=("flake.nix",), languages=NIX)
EXPRESSIONS = BuildSystem(name="Nix", files=("default.nix", "shell.nix"), languages=NIX)
BUILD_SYSTEMS = frozenset({FLAKE.name, EXPRESSIONS.name})

# A flake output that builds or checks something (`packages.default`, `checks = ...`), not dev shells or the
# formatter. `packages = [ ... ]` lists a shell's tools; a name after a dot is an input's (`nixpkgs.legacyPackages`).
_BUILDING_OUTPUT = re.compile(
    r"(?<![.\w-])(?:packages|defaultPackage|checks|apps|defaultApp|overlays?|nixosModules?|nixosConfigurations|"
    r"darwinModules|darwinConfigurations|homeManagerModules|homeConfigurations|lib|templates|hydraJobs|"
    r"legacyPackages|bundlers)\s*(?:\.|=\s*[^\[\s])"
)
_DEV_SHELL = re.compile(r"\bdevShells?\b")


def _environment(project: Project) -> frozenset[str]:
    """Nix files that only set up a developer environment: every shell.nix, and flakes that output only dev shells."""
    found = set()
    for path in project.files():
        name = PurePosixPath(path).name
        if name == "shell.nix":
            found.add(path)
        elif name == "flake.nix":
            text = project.read_text(path)
            if _DEV_SHELL.search(text) and not _BUILDING_OUTPUT.search(text):
                found.add(path)
    return frozenset(found)


# --- Tests: the flake's checks ---------------------------------------------------------------------------------------

FLAKE_CHECKS = TestFiles(
    name="flake checks (a checks output in flake.nix)",
    languages=NIX,
    path=re.compile(r"(?:^|/)flake\.nix$"),
    contains=re.compile(r"\bchecks\b"),
)


def _runs_checks(command: Command, _facts: Facts) -> Run | None:
    """`nix flake check` builds every check; `nix build` does when it names them (`.#checks.x86_64-linux.tests`)."""
    argv = resolved(command)
    if starts_with(argv, ("nix", "flake", "check")) is not None:
        return tested()
    return tested() if starts_with(argv, ("nix", "build")) and any("checks" in word for word in argv) else None


FLAKE_CHECK = test_runner(
    name="nix flake check",
    languages=NIX,
    how="nix flake check (or nix build .#checks.<system>.<check>)",
    runs=_runs_checks,
    tests=tests_of(FLAKE_CHECKS.name),
)


# --- Formatting -----------------------------------------------------------------------------------------------------


# --- treefmt: `nix fmt` or `treefmt` runs the formatters treefmt.toml lists. With `--ci` (`--fail-on-change`) any
# change fails the run, so statix's and deadnix's fixes act as checks.
TREEFMT_FILES = ("treefmt.toml", ".treefmt.toml")
# treefmt-nix's module, configuring treefmt in Nix code (upstream #266).
TREEFMT_NIX_FILES = ("treefmt.nix", "nix/treefmt.nix")
_FAILING_FORMS = {"statix": ("statix", "check"), "deadnix": ("deadnix", "--fail")}
# treefmt-nix programs whose name is not their command (a subcommand of a larger tool).
_PROGRAM_COMMANDS = {
    "ruff-check": ("ruff", "check"),
    "ruff-format": ("ruff", "format"),
    "terraform": ("terraform", "fmt"),
    "taplo": ("taplo", "format"),
    "dprint": ("dprint", "fmt"),
    "biome": ("biome", "format"),
}
# `programs.<name>.enable = true;`, and inside a `programs = { ... };` set, `<name>.enable = true;` or
# `<name> = { enable = true; ... };`.
_PROGRAM_ENABLED = re.compile(r"\bprograms\.([\w-]+)\.enable\s*=\s*true\b")
_PROGRAMS_SET = re.compile(r"\bprograms\s*=\s*\{")
_ENABLED_IN_SET = re.compile(r"(?<![\w.-])([\w-]+)(?:\.enable\s*=\s*true\b|\s*=\s*\{[^{}]*\benable\s*=\s*true\b)")


def _treefmt_file(command: Command, context: Context) -> str | None:
    paths = (joined(command.directory, name) for name in (*TREEFMT_FILES, *TREEFMT_NIX_FILES))
    return next((path for path in paths if context.project.exists(path)), None)


def _set_body(text: str, start: int) -> str:
    """The text of the attribute set whose `{` is just before `start`, to its matching `}`."""
    depth = 1
    for index in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start:index]
    return text[start:]


def _nix_programs(text: str) -> dict[str, object]:
    """The programs a treefmt-nix module enables, as treefmt.toml's formatters (see `_formatter_argv`)."""
    names = _PROGRAM_ENABLED.findall(text)
    for found in _PROGRAMS_SET.finditer(text):
        names += _ENABLED_IN_SET.findall(_set_body(text, found.end()))
    formatters: dict[str, object] = {}
    for name in dict.fromkeys(names):
        program, *options = _PROGRAM_COMMANDS.get(name, (name,))
        formatters[name] = {"command": program, "options": options}
    return formatters


def _formatter_argv(formatter: object, failing: bool) -> tuple[str, ...] | None:
    """What a treefmt formatter runs: its command (a `treefmt-` wrapper named for its tool) and options."""
    if not isinstance(formatter, dict) or not isinstance(program := formatter.get("command"), str):
        return None
    tool = PurePosixPath(program).name.removeprefix("treefmt-")
    options = formatter.get("options")
    words = (tool, *(map(str, options) if isinstance(options, list) else ()))
    return _FAILING_FORMS.get(tool, words) if failing else words


def _treefmt_configuration(path: str, context: Context) -> object:
    """The formatters treefmt.toml's `[formatter.*]` lists, or a treefmt-nix module enables."""
    text = context.project.read_text(path)
    if path.endswith(".nix"):
        return _nix_programs(text)
    document = read_toml(text)
    return document if isinstance(document, Unreadable) else nested(document, "formatter")


def _treefmt_formatters(command: Command, context: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if not starts_with(argv, ("nix", "fmt"), ("treefmt",)) or (path := _treefmt_file(command, context)) is None:
        return None
    formatters = _treefmt_configuration(path, context)
    if isinstance(formatters, Unreadable):
        return [formatters.unknown(path, f"the treefmt configuration {path}")]
    failing = any(word in ("--ci", "--fail-on-change") for word in argv)
    return [
        Invocation(argv=found, line=f"treefmt's {name} formatter", origin=Origin(path=path, at=("formatter", name)))
        for name, formatter in (formatters.items() if isinstance(formatters, dict) else ())
        if (found := _formatter_argv(formatter, failing)) is not None
    ] or None


TREEFMT = CommandExpander(name="treefmt formatters", expand=_treefmt_formatters)

# nixfmt and alejandra are not configurable; `nix fmt` runs whatever the flake's `formatter` output is.
NIXFMT = format_tool(
    name="nixfmt",
    languages=NIX,
    can={Enforcement.CHECK: "nixfmt --check .", Enforcement.APPLY: "nixfmt ."},
    formats=flagged(("nixfmt",), ("nixpkgs-fmt",), checks=("--check", "-c")),
    style=defined_by(),
)
ALEJANDRA = format_tool(
    name="alejandra",
    languages=NIX,
    can={Enforcement.CHECK: "alejandra --check .", Enforcement.APPLY: "alejandra ."},
    formats=flagged(("alejandra",), checks=("--check", "-c")),
    style=defined_by(),
)


def _nix_fmt(command: Command, facts: Facts) -> Run | None:
    """`nix fmt` applies the flake's formatter; with `--check`, `-c` or treefmt's `--ci` passed through, it checks."""
    return flagged(("nix", "fmt"), checks=("--check", "-c", "--fail-on-change", "--ci"))(command, facts)


NIX_FMT = format_tool(
    name="nix fmt",
    languages=NIX,
    can={Enforcement.CHECK: "nix fmt -- --check .", Enforcement.APPLY: "nix fmt"},
    formats=_nix_fmt,
    style=defined_by(),
)


# --- Lints: the warnings Nix does not have --------------------------------------------------------------------------

STATIX = analyzer(
    name="statix",
    languages=NIX,
    how="statix check .",
    analyses=when(starts(("statix", "check")), analysed),
)
DEADNIX = analyzer(
    name="deadnix",
    languages=NIX,
    how="deadnix --fail .",
    analyses=when(starts(("deadnix",)), analysed),
)
STATIX_RUNS = Requirement(name="statix", tools=("statix",))
DEADNIX_RUNS = Requirement(name="deadnix", tools=("deadnix",))
# statix check exits non-zero on a finding; deadnix only with --fail (-f).
STATIX_FAILS = Requirement(name="statix check, which fails on any finding", tools=("statix",))
DEADNIX_FAILS = Requirement(
    name="deadnix --fail", runs=re.compile(r"\bdeadnix\b(?=.*\s(?:--fail|-f)\b)"), hints=("deadnix",)
)

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=NIX,
    requirements=always(STATIX_RUNS, DEADNIX_RUNS),
    words=Wording(
        kind="Nix lints",
        searched="CI configuration",
        hint="run statix check and deadnix over the expressions in CI (nix run nixpkgs#statix -- check .)",
    ),
)
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=NIX,
    requirements=always(STATIX_FAILS, DEADNIX_FAILS),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration",
        hint="run statix check (which fails on any finding) and deadnix --fail in CI",
    ),
)


# --- Outputs --------------------------------------------------------------------------------------------------------

RESULT_LINKS = BuildOutput(
    languages=NIX,
    build_systems=BUILD_SYSTEMS,
    name="the result symlinks nix build leaves",
    globs=ignored_at_top_level(r"result|result-\*|result\*"),
    paths=("result", "result-bin"),
    hint="consider ignoring result and result-*",
    artifacts=("result", "result-*"),
)


# --- Launchers: the commands nix runs in turn -------------------------------------------------------------------------


def _installable_program(installable: str) -> str:
    """The program an installable names: `nixpkgs#statix` and `.#checks.x86_64-linux.statix` run statix."""
    return installable.rpartition("#")[2].rpartition(".")[2] or installable


def _nix_launched(command: Command, _context: Context) -> list[Expansion] | None:
    """`nix run <installable> -- <args>` runs its program; `nix develop` or `nix shell` with `-c` runs the command."""
    argv = resolved(command)
    if starts_with(argv, ("nix", "run")) is not None:
        words = argv[2:]
        installable = next((word for word in words if not word.startswith("-")), None)
        if installable is None or "--" not in words:
            return []
        return [Launched(argv=(_installable_program(installable), *after_separator(words)))]
    if starts_with(argv, ("nix", "develop"), ("nix", "shell")) is None:
        return None
    flag = next((word for word in argv if word in ("-c", "--command")), None)
    launched = argv[argv.index(flag) + 1 :] if flag is not None else ()
    return [Launched(argv=launched)] if launched else []


NIX_LAUNCHERS = CommandExpander(name="nix run", expand=_nix_launched)
_DEVENV_VALUED = frozenset({"--system", "-s", "--option", "-O", "--max-jobs", "-j", "--cores", "-u", "--profile"})


def _devenv_shell(command: Command, _context: Context) -> list[Expansion] | None:
    """`devenv [<options>] shell [--] <command>` runs the command in devenv.nix's environment (any devenv path)."""
    argv = resolved(command)
    if program(argv) != "devenv":
        return None
    words = iter(argv[1:])
    for word in words:
        if word in _DEVENV_VALUED:
            next(words, None)
        elif not word.startswith("-"):
            if word != "shell":
                return None
            rest = tuple(words)
            launched = rest[1:] if rest[:1] == ("--",) else rest
            return [Launched(argv=launched)] if launched else []
    return None


DEVENV_SHELL = CommandExpander(name="devenv shell", expand=_devenv_shell)


# --- Recognition, toolchain and the systems axis ---------------------------------------------------------------------

# The version a job that uses a toolchain without naming one gets (`project_validator.platforms.DEFAULT_VERSION`).
DEFAULT_VERSION = "default"
_SYSTEMS = r"(?:x86_64|aarch64|i686|armv7l|riscv64|powerpc64le)-(?:linux|darwin)"
# The system a runner builds for, when the job names none.
_RUNNER_SYSTEMS = {"linux": "x86_64-linux", "macos": "aarch64-darwin"}

NIX_ECOSYSTEM = Ecosystem(
    label="Nix",
    links={"Nix": "https://nixos.org/"},
    languages=NIX,
    build_systems=(FLAKE, EXPRESSIONS),
    source_suffixes={".nix": NIX_LANGUAGE},
    environment_files=_environment,
    # Nix jobs vary by system built for (`system: aarch64-linux`), not by version.
    toolchain=toolchain_patterns(
        NIX_LANGUAGE,
        programs=(
            "nix",
            "nix-build",
            "nix-shell",
            "nix-env",
            "nix-instantiate",
            "nixfmt",
            "nixpkgs-fmt",
            "alejandra",
            "statix",
            "deadnix",
            "cachix",
        ),
        actions=("install-nix-action", "nix-installer-action", "nix-quick-install-action", "cachix-action"),
        # Not inside another name: `aarch64-linux-gnu-gcc` is a cross compiler.
        labelled=((re.compile(rf"(?<![\w-])({_SYSTEMS})(?![\w-])"), "{}"),),
    ),
)


def _systems(job: Job) -> frozenset[str]:
    """The systems a job builds for: those it names, else its runner's own when it uses Nix (none on Windows)."""
    named = toolchain_versions(job.toolchains, NIX_LANGUAGE)
    if named - {DEFAULT_VERSION}:
        return frozenset(named - {DEFAULT_VERSION})
    runner = _RUNNER_SYSTEMS.get(job.os)
    return frozenset({runner}) if named and runner is not None else frozenset()


def _runner_system(job: Job) -> bool:
    return toolchain_versions(job.toolchains, NIX_LANGUAGE) == {DEFAULT_VERSION}


SYSTEMS = ToolchainAxis(languages=NIX, noun="system", of_job=_systems, runner_default=_runner_system)


__all__ = ["NIX_ECOSYSTEM", "SYSTEMS"]
