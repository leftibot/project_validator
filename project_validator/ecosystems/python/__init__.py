"""Python: packaged with pyproject.toml or setup.py, judged by the interpreter versions CI runs."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from pathlib import PurePosixPath

from project_validator import yaml_support
from project_validator.build_systems.model import standalone_package
from project_validator.core import Context, Project
from project_validator.ecosystems.model import BuildSystem, Ecosystem, toml_members, toolchain_patterns
from project_validator.facts import Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.arguments import has_option, option_values, program, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, floors, measured, reported, thresholds
from project_validator.facts.dependencies import (
    Dependencies,
    Locked,
    PackageManager,
    declared,
    lockfile_reader,
    manifest_reader,
)
from project_validator.facts.expansion import Action, CommandExpander, Expansion, Launched, joined, launcher
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.history import package_version_reader
from project_validator.facts.licenses import declared_license_reader, toml_license
from project_validator.facts.manifests import Unreadable, load_toml, nested, read_toml
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.paths import directory_of
from project_validator.facts.practices import (
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    command_text,
    required,
    requirement_reader,
)
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, ini_settings, toml_settings
from project_validator.facts.shebangs import by_shebang
from project_validator.facts.shell import split_words
from project_validator.facts.testing import TestFile, TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import (
    ANCHORED,
    GLOB,
    Claim,
    Run,
    Scoping,
    ToolRun,
    defined_by,
    either,
    starts,
    when,
    within,
)
from project_validator.facts.versions import declared_version_reader, pinned_file, toml_version
from project_validator.text import Pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.scanners import multi_language_scanners

PYTHON_ONLY = frozenset({"Python"})
PYTHON_PACKAGING = BuildSystem(
    name="Python packaging",
    files=("pyproject.toml", "setup.py"),
    languages=PYTHON_ONLY,
    members=toml_members("tool", "uv", "workspace"),
    standalone=standalone_package,
)


def _read_ruff(path: str, text: str) -> Iterator[Fact]:
    """ruff's settings: `[tool.ruff]` in pyproject.toml, or the whole of ruff.toml."""
    tables = ("tool", "ruff") if PurePosixPath(path).name == "pyproject.toml" else ()
    return toml_settings("ruff", path, text, *tables)


RUFF_SETTINGS = SettingsReader(name="ruff", files=("ruff.toml", ".ruff.toml", "pyproject.toml"), read=_read_ruff)
RUFF_SCOPE = Scoping(
    tools=("ruff check", "ruff format"),
    settings="ruff",
    excludes=("exclude", "extend-exclude", "lint.exclude", "lint.extend-exclude", "format.exclude"),
    options=("--exclude", "--extend-exclude"),
)
BLACK_SETTINGS = SettingsReader(
    name="black",
    files=("pyproject.toml",),
    read=lambda path, text: toml_settings("black", path, text, "tool", "black"),
)


# `ruff format`, and the ruff-format pre-commit hook, which applies it.
RUFF_FORMATS = either(
    flagged(("ruff", "format"), checks=("--check", "--diff", "--exit-non-zero-on-format")),
    flagged(("ruff-format",), checks=()),
)
RUFF_FORMAT = format_tool(
    name="ruff format",
    languages=PYTHON_ONLY,
    can={Enforcement.CHECK: "ruff format --check", Enforcement.APPLY: "ruff format"},
    formats=RUFF_FORMATS,
    style=defined_by(settings=("ruff",)),
    reads=("ruff",),
)
BLACK = format_tool(
    name="black",
    languages=PYTHON_ONLY,
    can={Enforcement.CHECK: "black --check", Enforcement.APPLY: "black"},
    formats=flagged(("black",), checks=("--check",), reports=("--diff",)),
    style=defined_by(settings=("black",)),
    reads=("black",),
)
# autopep8 and yapf, with pycodestyle's or yapf's settings. autopep8 fails on a change with --exit-code; so does
# `yapf --diff`.
AUTOPEP8 = format_tool(
    name="autopep8",
    languages=PYTHON_ONLY,
    can={Enforcement.CHECK: "autopep8 --diff --exit-code", Enforcement.APPLY: "autopep8 -i"},
    formats=flagged(("autopep8",), checks=("--exit-code",), applies=("-i", "--in-place")),
    style=defined_by(),
)
YAPF = format_tool(
    name="yapf",
    languages=PYTHON_ONLY,
    can={Enforcement.CHECK: "yapf --diff", Enforcement.APPLY: "yapf -i"},
    formats=flagged(("yapf",), checks=("-d", "--diff"), applies=("-i", "--in-place")),
    style=defined_by(),
)
# The black action checks (`--check --diff`) unless its options differ; ruff's action runs ruff's `args`.
BLACK_ACTION = Action(
    name="psf/black",
    runs=lambda inputs: (
        ("black", *split_words(inputs.get("options", "--check --diff")), *split_words(inputs.get("src", "."))),
    ),
)
RUFF_ACTION = Action(
    name="astral-sh/ruff-action", runs=lambda inputs: (("ruff", *split_words(inputs.get("args", "check"))),)
)


_TRUE = frozenset({"true", "1", "yes", "on"})
COVERAGE_FILES = (".coveragerc", "setup.cfg", "tox.ini", "pyproject.toml")


def _coverage_sections(path: str) -> Callable[[str], str | None]:
    """The INI sections coverage.py reads in `path`: `[run]` in its own file, `[coverage:run]` in any."""
    own = PurePosixPath(path).name not in ("setup.cfg", "tox.ini")

    def prefix(section: str) -> str | None:
        if section.startswith("coverage:"):
            return f"{section.removeprefix('coverage:')}."
        return f"{section}." if own else None

    return prefix


def _read_coverage_settings(path: str, text: str) -> Iterator[Fact]:
    if path.endswith(".toml"):
        return toml_settings("coverage.py", path, text, "tool", "coverage")
    return ini_settings("coverage.py", path, text, _coverage_sections(path))


def _named_rcfile(command: Command) -> list[str]:
    argv = resolved(command)
    if program(argv) not in ("coverage", "pytest", "py.test"):
        return []
    named = [*option_values(argv, "--rcfile", "--cov-config"), *filter(None, [command.env.get("COVERAGE_RCFILE")])]
    return [joined(command.directory, path) for path in named]


COVERAGE_PY_SETTINGS = SettingsReader(
    name="coverage.py", files=COVERAGE_FILES, read=_read_coverage_settings, named_by=_named_rcfile
)
# What coverage.py measures: `source` packages or folders (any depth: a package may sit in src/), `include` and
# `omit` file patterns, and the same on the command line.
COVERAGE_SOURCE = Scoping(
    tools=("coverage.py", "pytest-cov"),
    settings="coverage.py",
    includes=("run.source",),
    how=GLOB,
    include_options=("--source", "--cov="),
    packages=True,
)
COVERAGE_FILES_SCOPE = Scoping(
    tools=("coverage.py", "pytest-cov"),
    settings="coverage.py",
    includes=("run.include",),
    excludes=("run.omit",),
    how=ANCHORED,
    options=("--omit",),
    include_options=("--include",),
)

# pytest reads its options from the first of these files with a pytest section.
_PYTEST_SECTIONS = {"pytest.ini": "pytest", "tox.ini": "pytest", "setup.cfg": "tool:pytest"}


def _read_pytest_settings(path: str, text: str) -> Iterator[Fact]:
    if path.endswith(".toml"):
        return toml_settings("pytest", path, text, "tool", "pytest", "ini_options")
    wanted = _PYTEST_SECTIONS[PurePosixPath(path).name]
    return ini_settings("pytest", path, text, lambda section: "" if section == wanted else None)


PYTEST_SETTINGS = SettingsReader(
    name="pytest", files=("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"), read=_read_pytest_settings
)


def _coverage_settings(command: Command, facts: Facts, named: str | None, key: str = "run.branch") -> Setting | None:
    """coverage.py's `key` setting in the file it reads: as given, else .coveragerc, else the first of setup.cfg,
    tox.ini and pyproject.toml with coverage settings."""
    candidates = [named] if named else [joined(command.directory, name) for name in COVERAGE_FILES]
    configuration = facts.configured("coverage.py", candidates)
    return facts.setting("coverage.py", key, paths=[configuration]) if configuration else None


def _branches(setting: Setting | None) -> bool:
    return setting is not None and (setting.value is True or str(setting.value).strip().lower() in _TRUE)


_COVDEFAULTS = re.compile(r"\bcovdefaults\b")
_COVDEFAULTS_FAIL_UNDER = ("covdefaults' fail_under: 100", 100)


def _covdefaults(command: Command, facts: Facts, named: str | None) -> Setting | None:
    """The `run.plugins` setting loading covdefaults (#882), which turns on branch coverage and sets `fail_under` to
    100 unless the configuration sets it."""
    plugins = _coverage_settings(command, facts, named, "run.plugins")
    return plugins if plugins is not None and _COVDEFAULTS.search(str(plugins.value)) else None


def _lines_and(branch: bool, *read: Setting | None, gate: tuple[bool, str, str] | None = None) -> Run:
    """Line (and, with `branch`, branch) coverage: measured, or with a `gate` reported and gated per it (on
    coverage.py's one blended figure), with why the threshold gates nothing when it doesn't."""
    found = (Granularity.LINE, Granularity.BRANCH if branch else None)
    settings = [setting for setting in read if setting is not None]
    if gate is None:
        return measured(*found, read=settings)
    gates, ungated, unread = gate
    return reported(*found, gated=found if gates else (), read=settings, ungated=ungated, unread=unread)


def _gate(
    words: tuple[str, ...], option: str, threshold: Setting | None, covdefaults: Setting | None
) -> tuple[bool, str, str]:
    """Whether coverage.py's threshold gates (see `floors`), and why not: the option wins over `fail_under`, which
    wins over covdefaults' 100."""
    given = thresholds(words, option)
    if not given and threshold is not None:
        given = [(f"{threshold.key}: {threshold.value}", threshold.value)]
    if not given and covdefaults is not None:
        given = [_COVDEFAULTS_FAIL_UNDER]
    return floors(given)


def _coverage_py(command: Command, facts: Facts) -> Run | None:
    """`coverage run` measures; `coverage report` (or `xml`, `json`, ...) reports, gating on `--fail-under` or
    `fail_under`."""
    argv = resolved(command)
    named = next(iter(_named_rcfile(command)), None)
    setting, covdefaults = _coverage_settings(command, facts, named), _covdefaults(command, facts, named)
    configured = _branches(setting) or covdefaults is not None
    if starts_with(argv, ("coverage", "run")):
        return _lines_and(has_option(argv, "--branch") or configured, setting, covdefaults)
    if not starts_with(argv, *(("coverage", report) for report in ("report", "xml", "json", "html", "lcov"))):
        return None
    branch = configured or any(
        starts_with(resolved(run), ("coverage", "run")) and has_option(resolved(run), "--branch")
        for run in facts.where(Command, job=command.job)
    )
    threshold = _coverage_settings(command, facts, named, "report.fail_under")
    gate = _gate(argv, "--fail-under", threshold, covdefaults)
    return _lines_and(branch, setting, threshold, covdefaults, gate=gate)


def _pytest_cov(command: Command, facts: Facts) -> Run | None:
    argv = resolved(command)
    if not starts_with(argv, ("pytest",), ("py.test",)):
        return None
    files = [joined(command.directory, name) for name in ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")]
    configuration = facts.configured("pytest", files)
    addopts = facts.setting("pytest", "addopts", paths=[configuration]) if configuration else None
    added = addopts.value if addopts is not None else ()
    words = (*argv, *(added if isinstance(added, tuple) else split_words(str(added))))
    if not has_option(words, "--cov"):
        return None
    named = next((joined(command.directory, path) for path in option_values(tuple(words), "--cov-config")), None)
    setting, covdefaults = _coverage_settings(command, facts, named), _covdefaults(command, facts, named)
    threshold = _coverage_settings(command, facts, named, "report.fail_under")
    gate = _gate(tuple(words), "--cov-fail-under", threshold, covdefaults)
    branch = has_option(words, "--cov-branch") or _branches(setting) or covdefaults is not None
    return _lines_and(branch, setting, addopts, threshold, covdefaults, gate=gate)


COVERAGE_PY = coverage_tool(
    name="coverage.py",
    languages=PYTHON_ONLY,
    can={Granularity.LINE: "coverage run", Granularity.BRANCH: "coverage run --branch"},
    measures=_coverage_py,
    reads=("coverage.py",),
    # One blended figure gates both.
    gates=dict.fromkeys((Granularity.LINE, Granularity.BRANCH), "coverage.py fail_under"),
)
PYTEST_COV = coverage_tool(
    name="pytest-cov",
    languages=PYTHON_ONLY,
    can={Granularity.LINE: "pytest --cov", Granularity.BRANCH: "pytest --cov --cov-branch"},
    measures=_pytest_cov,
    reads=("pytest", "coverage.py"),
    gates=dict.fromkeys((Granularity.LINE, Granularity.BRANCH), "pytest --cov-fail-under"),
)

_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)?)?|pypy\d*|py")
# Interpreter options that take a value (`-W error`).
_INTERPRETER_VALUES = frozenset({"-W", "-X", "--check-hash-based-pycs"})


def _after_options(argv: tuple[str, ...]) -> tuple[str, ...]:
    """What a Python interpreter runs after its options (`-m module …`, a script, `-c` code); () if not Python."""
    if not _PYTHON.fullmatch(program(argv)):
        return ()
    index = 1
    while index < len(argv):
        word = argv[index]
        if word.startswith("-m") or word in ("-", "-c") or not word.startswith("-"):
            return argv[index:]
        index += 2 if word in _INTERPRETER_VALUES else 1
    return ()


def _python_module(command: Command, _: Context) -> list[Expansion] | None:
    """`python -m module` runs as the module's command (`python -m pytest` as `pytest`)."""
    run = _after_options(resolved(command))
    if not run[:1] or not run[0].startswith("-m"):
        return None
    module, words = (run[0][2:], run[1:]) if len(run[0]) > 2 else (run[1] if len(run) > 1 else "", run[2:])
    return [Launched(argv=(module, *words))] if module else []


PYTHON_MODULES = CommandExpander(name="python -m", expand=_python_module)
# coverage.py's options that take a value, before the module or script it runs.
_COVERAGE_RUN_VALUES = frozenset(
    {"--rcfile", "--source", "--include", "--omit", "--context", "--data-file", "--concurrency"}
)


def _coverage_run(command: Command, _: Context) -> list[Expansion] | None:
    """`coverage run -m module` runs the module as `python -m` does."""
    argv = resolved(command)
    if argv[:2] != ("coverage", "run"):
        return None
    words = iter(argv[2:])
    for word in words:
        if word == "-m":
            module = next(words, "")
            return [Launched(argv=(module, *words))] if module else []
        if word in _COVERAGE_RUN_VALUES:
            next(words, None)
        elif not word.startswith("-"):
            return None
    return None


COVERAGE_RUN = CommandExpander(name="coverage run -m", expand=_coverage_run)
# The runners that run a command in the project's environment.
PYTHON_RUNNERS = launcher(
    "Python environment runners",
    (("uv", "run"), ("uvx",), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("hatch", "run"), ("pipx", "run")),
    with_values=frozenset(
        {
            "--with",
            "--python",
            "-p",
            "--group",
            "--only-group",
            "--no-group",
            "--extra",
            "--package",
            "--directory",
            "--project",
            "--env-file",
            "--from",
            "--spec",
            "--index",
        }
    ),
)


PYTHON_TEST_FILES = TestFiles(
    name="test_*.py, *_test.py or tests/*_tests.py files",
    languages=PYTHON_ONLY,
    # `*_tests.py` only under a tests directory, where `discover -p "*tests.py"` finds them.
    path=re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$|(?:^|/)tests?/(?:[^/]+/)*[^/]*_tests\.py$"),
)
_PYTHON_TESTS = tests_of(PYTHON_TEST_FILES.name)
# Other modules whose classes are unittest test cases (a `tests.py` run via `unittest.main()`; upstream #482). Names
# matched above are excluded: they are tests already.
UNITTEST_CASES = TestFiles(
    name="unittest.TestCase classes in other .py files",
    languages=PYTHON_ONLY,
    path=re.compile(rf"^(?!.*(?:{PYTHON_TEST_FILES.path.pattern}))(?:.*/)?[^/]+\.py$"),
    contains=re.compile(r"^\s*class\s+\w+\s*\(\s*(?:unittest\.)?(?:IsolatedAsyncio)?TestCase\s*[,)]", re.MULTILINE),
)
_TEST_KINDS = frozenset({PYTHON_TEST_FILES.name, UNITTEST_CASES.name})


def _runs_tests(*programs: str, heuristic: bool = False) -> Claim:
    return lambda command, _facts: tested(heuristic=heuristic) if program(resolved(command)) in programs else None


def _runs_test_file(command: Command, facts: Facts) -> Run | None:
    """The interpreter running a test file as a script (`python tests.py`)."""
    script = _after_options(resolved(command))[:1]
    path = joined(command.directory, script[0]) if script and not script[0].startswith("-") else None
    found = any(test.origin.path == path for test in facts.of(TestFile) if test.kind in _TEST_KINDS)
    return tested() if found else None


PYTEST = test_runner(
    name="pytest", languages=PYTHON_ONLY, how="pytest", runs=_runs_tests("pytest", "py.test"), tests=_PYTHON_TESTS
)
# `python -m unittest` runs as `unittest` (see PYTHON_MODULES).
UNITTEST = test_runner(
    name="unittest",
    languages=PYTHON_ONLY,
    how="unittest",
    runs=either(_runs_tests("unittest"), _runs_test_file),
    tests=_PYTHON_TESTS,
)
# unittest running UNITTEST_CASES (never suggested: better to use the test file names above).
UNITTEST_MODULES = test_runner(
    name="unittest's test cases",
    languages=PYTHON_ONLY,
    how="",
    runs=lambda _command, _facts: None,
    tests=tests_of(UNITTEST_CASES.name),
)
# Stubs are tested by mypy's stubtest against the module at runtime (docs/rules.md section 4): its tests are the stubs.
STUB_FILES = TestFiles(name="stubs (*.pyi) stubtest checks", languages=PYTHON_ONLY, path=re.compile(r"\.pyi$"))
# `python -m mypy.stubtest` runs as `mypy.stubtest` (see PYTHON_MODULES). Never suggested: it tests stubs only.
STUBTEST = test_runner(
    name="stubtest",
    languages=PYTHON_ONLY,
    how="",
    runs=_runs_tests("stubtest", "mypy.stubtest"),
    tests=tests_of(STUB_FILES.name, own_runs=True),
)
# nox sessions are Python code we do not read: a nox run is taken to run the tests.
NOX = test_runner(
    name="nox", languages=PYTHON_ONLY, how="nox", runs=_runs_tests("nox", heuristic=True), tests=_PYTHON_TESTS
)


def _setting(name: str, regex: str) -> Pattern:
    return Pattern(name, re.compile(regex, re.MULTILINE))


WARNING_SETTINGS_FILES = ("pyproject.toml", "setup.cfg", "tox.ini", "pytest.ini")

# Python's warning filter actions: of two filters for all warnings, the later wins (`-W error -W ignore`; pytest's
# filterwarnings list, whose later entries take precedence).
_ACTIONS = "error|ignore|default|always|all|module|once"
_W = r"(?<![\w-])(?:-W[^\S\n]*|--pythonwarnings[=\s]+)[\"']?"
_ENV = r"\bPYTHONWARNINGS[\"']?[^\S\n]*[=:][^\S\n]*[\"']?"
_ENDS = r"(?=[\s\"',]|$)"
# The options of Python, pytest, or pytest's settings, before the filter (`python -X dev -W error`, `addopts = -W ...`).
_BEFORE = r"(?:\bpython[\d.]*|\bpy\.?test|\baddopts)\b[^\n]*?"
# A filterwarnings entry: in a TOML list or as an INI line, the first beside the key or one indented under it.
_TOML_ENTRY = r"\bfilterwarnings\s*=\s*\[[^\]]*?[\"']{entry}"
_INI_ENTRY = r"^[^\S\n]*filterwarnings[^\S\n]*=(?:[^\n]*\n[^\S\n]+)*?[^\S\n]*{entry}"


def _for_all(action: str) -> str:
    """`action` for all warnings, as the last such filter given: on a Python or pytest command line, in PYTHONWARNINGS,
    in pytest's addopts or its filterwarnings."""
    later = rf"(?![^\n]*?{_W}(?:{_ACTIONS}){_ENDS})"
    toml_later = rf"(?![^\]]*[\"'](?:{_ACTIONS})[\"'])"
    ini_later = rf"(?!(?:\n[^\S\n]+[^\n]*)*?\n[^\S\n]+(?:{_ACTIONS})[^\S\n]*$)"
    return (
        rf"{_BEFORE}{_W}{action}{_ENDS}{later}|{_ENV}{action}{_ENDS}"
        rf"|{_TOML_ENTRY.format(entry=action)}[\"']{toml_later}|{_INI_ENTRY.format(entry=action)}[^\S\n]*${ini_later}"
    )


def _for_some(action: str) -> str:
    """`action` for some warnings only, by category, message or module (`-W error::DeprecationWarning`)."""
    entry = rf"{action}:(?!:*[\"'\s]|:*$)"
    return (
        rf"{_BEFORE}{_W}{entry}|{_ENV}{entry}"
        rf"|{_TOML_ENTRY.format(entry=entry)}|{_INI_ENTRY.format(entry=entry)}"
    )


# Python reports problems such as deprecations as warnings: made errors, all of them (the rest of warnings-as-errors)
# or some (its core); lowered, Python's defaults in the test run (the core of compiler-warnings) are gone; dev mode
# shows them all (its rest, docs/rules.md section 2, #872).
PYTHON_WARNINGS = (
    _setting("all warnings as errors", _for_all("error")),
    _setting("one category of warnings as errors", _for_some("error")),
    _setting("-X dev", r"(?<![\w-])-X[^\S\n]*dev\b|\bPYTHONDEVMODE[\"']?[^\S\n]*[=:][^\S\n]*[\"']?1\b"),
    _setting(
        "Python warnings lowered",
        rf"{_for_all('ignore')}|(?:{_BEFORE}|\baddopts\b[^\n]*?)(?<![\w-])(?:-p[^\S\n]*no:warnings|--disable-(?:pytest-)?warnings)\b",
    ),
)
# What runs the code with Python's warnings: its test runners (docs/rules.md section 2: a CI run of it).
_TEST_RUNS = ("pytest", "unittest", "nox")
_ALL_ERRORS, _SOME_ERRORS, _DEV_MODE, _LOWERED = (
    replace(
        required(warning, reached_by=_TEST_RUNS),
        hints=("-W", "PYTHONWARNINGS", "--pythonwarnings", "filterwarnings", "addopts"),
    )
    for warning in PYTHON_WARNINGS
)
_DEV_MODE = replace(_DEV_MODE, hints=("-X", "PYTHONDEVMODE"))
_SOME_ERRORS = replace(_SOME_ERRORS, core_only=True)
PYTHON_WARNING_SETTINGS = requirement_reader(
    "Python warning settings", WARNING_SETTINGS_FILES, (_ALL_ERRORS, _SOME_ERRORS, _DEV_MODE, _LOWERED)
)
_LOWERS = re.compile(PYTHON_WARNINGS[-1].regex.pattern, re.MULTILINE)


def _lowering(facts: Facts) -> Iterator[str]:
    """The pytest settings lowering Python's default warnings, named where the core is missing."""
    return (setting.path for setting in facts.settings(PYTHON_WARNING_SETTINGS.name) if setting.key == _LOWERED.name)


def _lowers(run: ToolRun, facts: Facts) -> bool:
    """Whether a test run lowers Python's default warnings: on its command line or in its environment, or, for pytest,
    in the pytest settings above where it runs."""
    texts = (command_text(each) for each in facts.of(Command) if (each.origin, each.job) == (run.origin, run.job))
    if any(_LOWERS.search(text) for text in texts):
        return True
    places = (directory_of(path) for path in _lowering(facts)) if run.tool == PYTEST.name else ()
    return any(within(scope, place) for place in places for scope in run.scope)


_DEFAULTS = Requirement(name="the test run's default warnings", tools=_TEST_RUNS, undone=_lowers, lacking=_lowering)
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=PYTHON_ONLY,
    requirements=always(_DEFAULTS, _DEV_MODE),
    reads=(PYTHON_WARNING_SETTINGS.name,),
    words=Wording(
        kind="Python warning settings",
        separator=", ",
        hint="run the tests in CI keeping Python's default warnings (no -W ignore or -p no:warnings), in dev mode: "
        "PYTHONDEVMODE=1 in the step's environment (pytest-xdist's workers do not inherit -X dev)",
    ),
)

# Python's warnings-as-errors (docs/rules.md section 2): warnings made errors in what runs, one category the core.
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=PYTHON_ONLY,
    requirements=always(_ALL_ERRORS, _SOME_ERRORS),
    any_one=True,
    reads=(PYTHON_WARNING_SETTINGS.name,),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration and the pytest settings",
        hint='run the code with -W error (or filterwarnings = ["error"] in the pytest settings)',
    ),
)

# Python builds no binary, so no hardening rule applies.
_BANDIT_RULES = re.compile(r"S\d*|ALL")
_RULE_SELECTIONS = ("lint.select", "lint.extend-select", "select", "extend-select")


def _selects_bandit(values: Iterable[object]) -> bool:
    return any(_BANDIT_RULES.fullmatch(str(value).strip()) for value in values)


def _ruff_security(command: Command, facts: Facts) -> Run | None:
    """`ruff check` with flake8-bandit's rules (`S`) selected, on its command line or in its settings."""
    argv = resolved(command)
    if not starts_with(argv, ("ruff", "check")):
        return None
    if _selects_bandit(
        rule for value in option_values(argv, "--select", "--extend-select") for rule in value.split(",")
    ):
        return scanned()
    read = [
        setting
        for setting in facts.settings("ruff")
        if setting.key in _RULE_SELECTIONS and isinstance(setting.value, tuple) and _selects_bandit(setting.value)
    ]
    return scanned(read=read) if read else None


SECURITY_SCANNERS = (
    scanner(name="bandit", languages=PYTHON_ONLY, how="bandit -r .", scans=when(starts(("bandit",)), scanned)),
    scanner(
        name="ruff's bandit rules",
        languages=PYTHON_ONLY,
        how="ruff check with S selected",
        scans=_ruff_security,
        reads=("ruff",),
    ),
    *multi_language_scanners(PYTHON_ONLY),
)
# py-actions/flake8 runs flake8 over its `path` (default: the root) with its `args`.
FLAKE8_ACTION = Action(
    name="py-actions/flake8",
    runs=lambda inputs: (("flake8", *split_words(inputs.get("args", "")), inputs.get("path", ".")),),
)
BANDIT_ACTION = Action(name="PyCQA/bandit-action", runs=lambda _inputs: (("bandit", "-r", "."),))

AUDITORS = (
    auditor(name="pip-audit", languages=PYTHON_ONLY, how="pip-audit", audits=when(starts(("pip-audit",)), audited)),
    auditor(
        name="safety",
        languages=PYTHON_ONLY,
        how="safety scan",
        audits=when(starts(("safety", "scan"), ("safety", "check")), audited),
    ),
    *multi_ecosystem_audits(PYTHON_ONLY),
)
PIP_AUDIT_ACTION = Action(name="pypa/gh-action-pip-audit", runs=lambda _inputs: (("pip-audit",),))

BYTECODE = BuildOutput(
    languages=PYTHON_ONLY,
    name="Python bytecode",
    globs=ignored_at_top_level(r"__pycache__|\*\.py(?:c|\[[cod]+\])"),
    paths=(*directories("__pycache__"), "module.pyc"),
    hint="consider ignoring __pycache__/ and *.py[cod]",
    artifacts=("__pycache__/", "*.pyc", "*.pyo", "*.egg-info/", "/dist/", "/build/"),
)

PYPROJECT_LICENSE = declared_license_reader(
    name="pyproject.toml license", files=("pyproject.toml",), languages=PYTHON_ONLY, declared=toml_license("project")
)
REQUIRES_PYTHON = declared_version_reader(
    name="pyproject.toml requires-python",
    files=("pyproject.toml",),
    language="Python",
    declares=toml_version(("project", "requires-python")),
)
PYPROJECT_VERSION = package_version_reader(
    name="pyproject.toml version",
    files=("pyproject.toml",),
    declares=toml_version(("project", "version")),
)
PYTHON_VERSION_FILE = declared_version_reader(
    name=".python-version", files=(".python-version",), language="Python", declares=pinned_file
)


LOCKFILES = ("uv.lock", "poetry.lock", "pdm.lock", "Pipfile.lock", "pylock.toml", "pylock.*.toml")
HASH = re.compile(r"--hash[=\s]+\w+:")
SETUP_REQUIRES = re.compile(r"\binstall_requires\s*=")
PYTHON_PACKAGES = "Python packages"


def _pyproject_declares(_path: str, text: str) -> bool:
    """A pyproject.toml declares dependencies in `[project]`, or Poetry's, beyond Python itself."""
    manifest = load_toml(text)
    project = manifest.get("project")
    tool = manifest.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    poetry_dependencies = poetry.get("dependencies") if isinstance(poetry, dict) else None
    declared = isinstance(project, dict) and bool(project.get("dependencies"))
    return declared or (isinstance(poetry_dependencies, dict) and bool(set(poetry_dependencies) - {"python"}))


# A requirement's name (PEP 508): `requests>=2`, `rich[jupyter]; python_version < "3.12"`.
REQUIREMENT_NAME = re.compile(r"^\s*(?P<name>[A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)")
# A development-only requirements file, by its name.
_DEVELOPMENT_FILE = re.compile(r"dev|test|lint|doc|\bci\b|typing|check", re.IGNORECASE)


def _names(requirements: object) -> list[str]:
    """The names of a list of requirements (an `{include-group = ...}` names none)."""
    entries = requirements if isinstance(requirements, list) else []
    found = (REQUIREMENT_NAME.match(entry) for entry in entries if isinstance(entry, str))
    return [match["name"] for match in found if match]


def _poetry(table: object) -> list[str]:
    """A Poetry dependency table's packages, but Python itself and the project's own (`path = ...`)."""
    items = table.items() if isinstance(table, dict) else ()
    return [name for name, spec in items if name != "python" and not (isinstance(spec, dict) and "path" in spec)]


def _groups(table: object) -> Iterable[object]:
    """The groups a table holds by name (extras, dependency groups); none when it is not a table."""
    return table.values() if isinstance(table, dict) else ()


def _pyproject_dependencies(_path: str, text: str) -> Dependencies:
    """`[project]`'s and Poetry's dependencies and extras; dependency groups (PEP 735, Poetry, uv, PDM) are
    development ones."""
    manifest = load_toml(text)
    direct = _names(nested(manifest, "project", "dependencies"))
    for extra in _groups(nested(manifest, "project", "optional-dependencies")):
        direct += _names(extra)
    direct += _poetry(nested(manifest, "tool", "poetry", "dependencies"))
    development: list[str] = []
    for group in _groups(nested(manifest, "dependency-groups")):
        development += _names(group)
    for group in _groups(nested(manifest, "tool", "poetry", "group")):
        development += _poetry(nested(group, "dependencies"))
    development += _poetry(nested(manifest, "tool", "poetry", "dev-dependencies"))
    development += _names(nested(manifest, "tool", "uv", "dev-dependencies"))
    for group in _groups(nested(manifest, "tool", "pdm", "dev-dependencies")):
        development += _names(group)
    return direct, development


def _taken_from(directory: str, manifest: object) -> tuple[str, ...]:
    """Directories a pyproject.toml at `directory` takes code from: Poetry's `packages` (by `from`, else its own)
    and the keys of Polylith's `[tool.polylith.bricks]`."""
    poetry = nested(manifest, "tool", "poetry", "packages")
    entries = poetry if isinstance(poetry, list) else []
    found = [str(entry.get("from", ".")) if isinstance(entry, dict) else "." for entry in entries]
    bricks = nested(manifest, "tool", "polylith", "bricks")
    found += [str(key) for key in bricks] if isinstance(bricks, dict) else []
    return tuple(dict.fromkeys(posixpath.normpath(posixpath.join(directory, path)) for path in found))


def _code_elsewhere(project: Project) -> dict[str, tuple[str, ...]]:
    """Directories whose pyproject.toml takes all code from elsewhere (Polylith bricks), with where.

    Unparsable ones are skipped: units carry no unknown, and `PYPROJECT_DEPENDENCIES` reports the file as unknown."""
    found: dict[str, tuple[str, ...]] = {}
    for path in project.files():
        if PurePosixPath(path).name != "pyproject.toml":
            continue
        directory = directory_of(path)
        manifest = read_toml(project.read_text(path))
        if isinstance(manifest, Unreadable):
            continue
        taken = _taken_from(directory, manifest)
        if taken and not any(within(source, directory) for source in taken):
            found[directory] = taken
    return found


def _requirements_dependencies(path: str, text: str) -> Dependencies:
    """A requirements file's packages, without options (`-r`, `-e`) and URLs; development ones if its name says so
    (`requirements-dev.txt`)."""
    lines = (line.split("#", 1)[0] for line in text.splitlines())
    found = [match["name"] for line in lines if (match := REQUIREMENT_NAME.match(line)) and "://" not in line]
    return ([], found) if _DEVELOPMENT_FILE.search(PurePosixPath(path).name) else (found, [])


PYPROJECT_DEPENDENCIES = manifest_reader(
    name="Python dependencies",
    manager=PYTHON_PACKAGES,
    files=("pyproject.toml",),
    declares=_pyproject_declares,
    lists=_pyproject_dependencies,
)
SETUP_PY_DEPENDENCIES = manifest_reader(
    name="setup.py dependencies",
    manager=PYTHON_PACKAGES,
    files=("setup.py",),
    declares=lambda _path, text: bool(SETUP_REQUIRES.search(text)),
)


def _read_requirements(path: str, text: str) -> Iterator[Fact]:
    """A requirements file declares dependencies (except CI's own, in `.github`); pinned by hash, it locks them."""
    origin = Origin(path=path)
    if not path.startswith("."):
        yield declared(origin, PYTHON_PACKAGES, text, _requirements_dependencies)
    if HASH.search(text):
        yield Locked(origin=origin, manager=PYTHON_PACKAGES)


REQUIREMENTS = SettingsReader(
    name="requirements files",
    files=("*requirements*.txt", "requirements/*.txt", ".github/*requirements*.txt"),
    read=_read_requirements,
)
PYTHON_LOCKFILES = lockfile_reader(manager=PYTHON_PACKAGES, files=LOCKFILES)
PYTHON_PACKAGE_MANAGER = PackageManager(
    name=PYTHON_PACKAGES,
    languages=PYTHON_ONLY,
    lock_hint="lock them: commit uv.lock (uv lock), poetry.lock, pdm.lock or pylock.toml, or pin requirements "
    "with hashes (pip-compile --generate-hashes) and install them with --require-hashes",
)


CONDA = "conda packages"


def _conda_declares(_path: str, text: str) -> bool:
    """A conda environment file's `dependencies` list is non-empty (a `YamlError` makes the manifest unknown)."""
    environment = yaml_support.load(text)
    return isinstance(environment, dict) and bool(environment.get("dependencies"))


CONDA_ENVIRONMENT = manifest_reader(
    name="conda environment",
    manager=CONDA,
    files=("environment.yml", "environment.yaml"),
    declares=_conda_declares,
)
# conda-lock's unified lockfiles and its explicit per-platform ones.
CONDA_LOCKFILES = lockfile_reader(manager=CONDA, files=("conda-lock.yml", "*.conda-lock.yml", "conda-*.lock"))
CONDA_PACKAGES = PackageManager(
    name=CONDA,
    languages=PYTHON_ONLY,
    lock_hint="lock them: commit conda-lock.yml (conda-lock) or an explicit spec (conda list --explicit)",
)

PYTHON = Ecosystem(
    locate=by_shebang({"python": "Python"}, ("",)),
    label="Python",
    links={"Python": "https://www.python.org/"},
    languages=PYTHON_ONLY,
    build_systems=(PYTHON_PACKAGING,),
    code_elsewhere=_code_elsewhere,
    source_suffixes={".py": "Python", ".pyi": "Python"},
    toolchain=toolchain_patterns(
        "Python",
        # `3.14t` is the free-threaded build, a separate toolchain.
        version=r"(\d+(?:\.(?:\d+|x))*t?|pypy[\d.]*)",
        inputs=("python-version",),
        images=("python",),
        image_version=r"(\d+(?:\.\d+)*)",
        more=(r"\bpython(\d\.\d+)\b",),
        programs=("python", "python3", ("pip", "install"), ("pip3", "install"), "pytest", "tox", "nox"),
        setup=("python",),
    ),
)

PYTHON_VERSIONS = versions_axis("Python version", "Python", PYTHON_ONLY)
