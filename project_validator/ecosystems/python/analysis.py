"""Python's static analyzers (ruff check, pylint, flake8) and type checkers (mypy, pyright, pyrefly, ty), and their
settings: an own file, a pyproject.toml `[tool.<name>]` table, or an INI section."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.core import Detail
from project_validator.facts import Command, Fact, Facts, Setting, resolved
from project_validator.facts.analysis import Strictness, analysed, analyzer, lints, type_checked, type_checker, unkept
from project_validator.facts.arguments import has_option, program
from project_validator.facts.expansion import Action, from_hook
from project_validator.facts.settings import Read, SettingsReader, ini_settings, json_settings, toml_settings
from project_validator.facts.suppressions import GLOBAL, Disabler, Marker, formatter_marker, keyed, listed
from project_validator.facts.tools import (
    ANCHORED,
    BY_SETTINGS,
    FIXES_ONLY,
    REGEX,
    Run,
    Scoping,
    defined_by,
    settings_read,
    starts,
    unless_off,
)
from project_validator.tools.limits import function_length_limiters

PYTHON = frozenset({"Python"})
_TRUE = frozenset({"true", "1", "yes", "on"})


def _reads(tool: str, *, tables: tuple[str, ...] = (), section: str | None = None) -> Read:
    """`tool`'s settings: pyproject.toml `[tool.<table>]`, an INI `section` (None: every section), or its own file."""

    def read(path: str, text: str) -> Iterable[Fact]:
        name = PurePosixPath(path).name
        if name == "pyproject.toml":
            return (fact for table in tables for fact in toml_settings(tool, path, text, "tool", table))
        if name.endswith(".toml"):
            return toml_settings(tool, path, text)
        if name.endswith(".json"):
            return json_settings(tool, path, text, comments=True)
        sections: Callable[[str], str | None] = (
            (lambda found: f"{found}.") if section is None else (lambda found: "" if found == section else None)
        )
        return ini_settings(tool, path, text, sections)

    return read


PYLINT_SETTINGS = SettingsReader(
    name="pylint", files=(".pylintrc", "pylintrc", "pyproject.toml"), read=_reads("pylint", tables=("pylint",))
)
FLAKE8_SETTINGS = SettingsReader(
    name="flake8", files=(".flake8", "setup.cfg", "tox.ini"), read=_reads("flake8", section="flake8")
)
MYPY_SETTINGS = SettingsReader(
    name="mypy",
    files=("mypy.ini", ".mypy.ini", "setup.cfg", "pyproject.toml"),
    read=_reads("mypy", tables=("mypy",), section="mypy"),
)
MYPY_SCOPE = Scoping(tools=("mypy",), settings="mypy", excludes=("exclude",), how=REGEX, single=True)
MYPY_FILES = Scoping(tools=("mypy",), settings="mypy", includes=("files",), how=ANCHORED, single=True)
PYRIGHT_SCOPE = Scoping(
    tools=("pyright",),
    settings="pyright",
    includes=("include",),
    excludes=("exclude",),
    how=ANCHORED,
    single=True,
    config_options=("-p", "--project"),
)
PYREFLY_SCOPE = Scoping(
    tools=("pyrefly",),
    settings="pyrefly",
    includes=("project-includes",),
    excludes=("project-excludes",),
    how=ANCHORED,
    single=True,
)
# Which codes find bugs, and which turn everything off, is policy: policy/diagnostics.toml (upstream #440).
_RUFF_PER_FILE = (
    "per-file-ignores",
    "lint.per-file-ignores",
    "extend-per-file-ignores",
    "lint.extend-per-file-ignores",
)
RUFF_DISABLED = Disabler(
    tool="ruff check",
    settings="ruff",
    disabled=keyed("ignore", "extend-ignore", "lint.ignore", "lint.extend-ignore", per_file=_RUFF_PER_FILE),
)
FLAKE8_DISABLED = Disabler(
    tool="flake8", settings="flake8", disabled=keyed("ignore", "extend-ignore", per_file=("per-file-ignores",))
)
PYLINT_DISABLED = Disabler(
    tool="pylint",
    settings="pylint",
    disabled=keyed("disable", "messages_control.disable", "MESSAGES CONTROL.disable"),
)


def _mypy_disabled(setting: Setting) -> Iterator[tuple[str, str]]:
    """mypy's disabled error codes, and `ignore_errors` (all of them)."""
    if setting.key == "disable_error_code":
        yield from ((code, GLOBAL) for code in listed(setting.value))
    elif setting.key == "ignore_errors" and str(setting.value).lower() == "true":
        yield "ignore_errors", GLOBAL


MYPY_DISABLED = Disabler(tool="mypy", settings="mypy", disabled=_mypy_disabled)
# flake8 and ruff read `noqa` in any case (#904).
_NOQA = re.compile(r"#\s*(?i:noqa)(?::\s*(?P<codes>[A-Z]+\d*(?:\s*,\s*[A-Z]+\d*)*))?(?P<reason>[^\n]*)")
# A whole file's `# flake8: noqa`, which ruff reads too, as it does its own; one naming codes is no blanket.
_FLAKE8_FILE = r"(?im)^#\s*flake8[:=]\s*noqa\s*$"
NOQA_RUFF = Marker(
    tool="ruff check", languages=PYTHON, pattern=_NOQA, blanket=re.compile(r"(?im)^#\s*(?:ruff|flake8):\s*noqa\s*$")
)
# black's markers, which ruff format obeys too (`policy/suppression_checks.toml`): comments on lines of their own.
FMT_OFF = formatter_marker("black", PYTHON, "Python", switches=(r"^\s*#\s*fmt:\s*off\b", r"^\s*#\s*fmt:\s*on\b"))
NOQA_FLAKE8 = Marker(tool="flake8", languages=PYTHON, pattern=_NOQA, blanket=re.compile(_FLAKE8_FILE))
TYPE_IGNORE = Marker(
    tool="mypy",
    languages=PYTHON,
    pattern=re.compile(r"#\s*type:\s*ignore(?:\[(?P<codes>[^\]]*)\])?(?P<reason>[^\n]*)"),
    blanket=re.compile(r"(?m)^#\s*mypy:\s*ignore-errors"),
)
PYLINT_DISABLE = Marker(
    tool="pylint",
    languages=PYTHON,
    # `disable` or `disable-next`, spaces allowed around `=` and after commas (#904).
    pattern=re.compile(r"#\s*pylint:\s*disable(?:-next)?\s*=\s*(?P<codes>[\w-]+(?:\s*,\s*[\w-]+)*)(?P<reason>[^\n]*)"),
    blanket=re.compile(r"(?m)^#\s*pylint:\s*skip-file"),
)
PYRIGHT_SETTINGS = SettingsReader(
    name="pyright",
    files=("pyrightconfig.json", "pyproject.toml"),
    read=_reads("pyright", tables=("pyright", "basedpyright")),
)
PYREFLY_SETTINGS = SettingsReader(
    name="pyrefly", files=("pyrefly.toml", "pyproject.toml"), read=_reads("pyrefly", tables=("pyrefly",))
)
TY_SETTINGS = SettingsReader(name="ty", files=("ty.toml", "pyproject.toml"), read=_reads("ty", tables=("ty",)))


def _programs(*names: str, subcommand: str | None = None) -> Callable[[Command], bool]:
    """Whether a command runs one of `names` (with `subcommand`, if given)."""
    return starts(*((name,) if subcommand is None else (name, subcommand) for name in names))


def ruff_check(command: Command) -> bool:
    """`ruff check`, and ruff's lint hooks (`ruff`, `ruff-check`); `ruff-format` only formats."""
    argv = resolved(command)
    if program(argv) == "ruff-check":
        return True
    return program(argv) == "ruff" and (argv[1:2] == ("check",) or (from_hook(command) and argv[1:2] != ("format",)))


def ruff_fixes(command: Command, facts: Facts) -> str:
    """Why a ruff check run is weaker for its fixes: `--fix-only` reports nothing it leaves; `--fix`, or `fix = true`
    in the settings it reads, unless `--exit-non-zero-on-fix` fails on them or they are kept (see `unkept`); ""
    otherwise."""
    argv = resolved(command)
    if has_option(argv, "--fix-only"):
        return FIXES_ONLY
    if has_option(argv, "--exit-non-zero-on-fix", "--no-fix"):
        return ""
    configured = any(setting.value is True for setting in settings_read("ruff", command, facts) if setting.key == "fix")
    return unkept(command, facts) if configured or has_option(argv, "--fix") else ""


def _ruff_check(command: Command, facts: Facts) -> Run | None:
    return analysed(advisory=ruff_fixes(command, facts)) if ruff_check(command) else None


RUFF_CHECK = analyzer(
    name="ruff check",
    languages=PYTHON,
    how="ruff check",
    analyses=_ruff_check,
    rules=defined_by(named=("ruff.toml", ".ruff.toml"), settings=("ruff",)),
    reads=("ruff",),
)


def _every_message_off(_command: Command, facts: Facts) -> str:
    """Why pylint checks nothing: every message disabled and none re-enabled; else "" (upstream #477)."""
    found = facts.settings("pylint")
    blanket = set(policy_tables.load("diagnostics")["pylint"]["blanket"])
    off = next(
        (setting for setting in found if _option(setting) == "disable" and blanket & set(listed(setting.value))), None
    )
    if off is None or any(_option(setting) == "enable" and listed(setting.value) for setting in found):
        return ""
    return Detail.at(f"{BY_SETTINGS}turn every message off: {off.path} {off.key} = {off.value}", off.origin)


def _option(setting: Setting) -> str:
    """A pylint setting's option without its section (`MESSAGES CONTROL.disable` is `disable`)."""
    return setting.key.rpartition(".")[2]


PYLINT = analyzer(
    name="pylint",
    languages=PYTHON,
    how="pylint",
    analyses=unless_off(lints(_programs("pylint")), _every_message_off),
    rules=defined_by(named=(".pylintrc", "pylintrc"), settings=("pylint",)),
    reads=("pylint",),
)
FLAKE8 = analyzer(
    name="flake8",
    languages=PYTHON,
    how="flake8",
    analyses=lints(_programs("flake8", "pflake8", "flake8p")),
    rules=defined_by(named=(".flake8",), settings=("flake8",)),
    reads=("flake8",),
)


def _enabled(setting: Setting | None, *values: str) -> bool:
    if setting is None:
        return False
    if isinstance(setting.value, bool):
        return setting.value
    return str(setting.value).strip().lower() in (values or _TRUE)


def _mypy(command: Command, facts: Facts) -> Run | None:
    """mypy (or dmypy, or its pre-commit hook), strict with `--strict` or `strict = true` in its configuration."""
    if not _programs("mypy", "dmypy")(command):
        return None
    setting = facts.setting("mypy", "strict")
    strict = has_option(resolved(command), "--strict") or _enabled(setting)
    return type_checked(strict=strict, read=[setting] if setting else ())


def _pyright(command: Command, facts: Facts) -> Run | None:
    """pyright or basedpyright, strict when `typeCheckingMode` is strict (or basedpyright's all)."""
    if not _programs("pyright", "basedpyright")(command):
        return None
    setting = facts.setting("pyright", "typeCheckingMode")
    return type_checked(strict=_enabled(setting, "strict", "all"), read=[setting] if setting else ())


def _checks(runs: Callable[[Command], bool]) -> Callable[[Command, Facts], Run | None]:
    return lambda command, _facts: type_checked(strict=False) if runs(command) else None


MYPY = type_checker(
    name="mypy",
    languages=PYTHON,
    can={Strictness.CHECKS: "mypy", Strictness.STRICT: "strict = true in [tool.mypy] (or mypy --strict)"},
    checks=_mypy,
    configuration=defined_by(named=("mypy.ini", ".mypy.ini"), settings=("mypy",)),
    reads=("mypy",),
)
PYRIGHT = type_checker(
    name="pyright",
    languages=PYTHON,
    can={Strictness.CHECKS: "pyright (or basedpyright)", Strictness.STRICT: "pyright's typeCheckingMode = strict"},
    checks=_pyright,
    configuration=defined_by(named=("pyrightconfig.json",), settings=("pyright",)),
    reads=("pyright",),
)
PYREFLY = type_checker(
    name="pyrefly",
    languages=PYTHON,
    can={Strictness.CHECKS: "pyrefly check"},
    checks=_checks(_programs("pyrefly")),
    configuration=defined_by(named=("pyrefly.toml",), settings=("pyrefly",)),
    reads=("pyrefly",),
)
TY = type_checker(
    name="ty",
    languages=PYTHON,
    can={Strictness.CHECKS: "ty check"},
    checks=_checks(_programs("ty", subcommand="check")),
    configuration=defined_by(named=("ty.toml",), settings=("ty",)),
    reads=("ty",),
)
PYRIGHT_ACTION = Action(name="jakebailey/pyright-action", runs=lambda _inputs: (("pyright",),))

# No Python-specific function length limiter here; lizard measures it.
FUNCTION_LENGTH_LIMITERS = function_length_limiters(PYTHON)
