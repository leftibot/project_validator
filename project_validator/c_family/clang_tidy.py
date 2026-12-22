"""clang-tidy's `.clang-tidy` settings, and its readability-function-size check as a C/C++ function-length limit."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator.c_family.analysis import CLANG_TIDY, CLANG_TIDY_PROGRAM
from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts import Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.arguments import before_separator, option_values, program
from project_validator.facts.expansion import joined
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.settings import SettingsReader, yaml_settings
from project_validator.facts.suppressions import FILE, GLOBAL, Disabler, Marker
from project_validator.tools.limits import function_length_limiters

CLANG_TIDY_CHECK = "readability-function-size"
LENGTH_THRESHOLDS = ("LineThreshold", "StatementThreshold")
_OPTIONS = "CheckOptions"


def _read_clang_tidy(path: str, text: str) -> Iterator[Fact]:
    return yaml_settings("clang-tidy", path, text)


def _command_options(command: Command) -> tuple[str, ...]:
    """The words a clang-tidy command line gives clang-tidy, before `--`; none for another program."""
    argv = resolved(command)
    return before_separator(argv) if CLANG_TIDY_PROGRAM.fullmatch(program(argv)) else ()


def _given(command: Command) -> Iterator[Fact]:
    """The settings a clang-tidy command line gives (upstream #792), with the command as their origin: `--config=`'s
    replace a `.clang-tidy`'s, and `-checks=` is added to the checks of whichever applies (see `_function_size`)."""
    argv = _command_options(command)
    found = _configured(command.origin, option_values(argv, "-config", "--config"))
    given = next((fact for fact in found if isinstance(fact, Setting) and fact.key == "Checks"), None)
    globs = (str(given.value) if given else "", *option_values(argv, "-checks", "--checks"))
    if joined := ",".join(glob for glob in globs if glob):
        found = [fact for fact in found if fact is not given]
        found.append(Setting(origin=command.origin, tool="clang-tidy", key="Checks", value=joined))
    yield from found


def _configured(origin: Origin, configs: list[str]) -> list[Fact]:
    """The settings the last `--config=` gives, if any, always with `CheckOptions`: it replaces the file's."""
    if not configs:
        return []
    # Every fact takes the command's origin, so the path given is not kept.
    read = yaml_settings("clang-tidy", origin.path, configs[-1])  # pragma: no mutate
    found = [replace(fact, origin=origin) for fact in read]
    if not any(isinstance(fact, Setting) and fact.key.startswith(_OPTIONS) for fact in found):
        # Only the key says the config gives options: its value is never read.
        found.append(Setting(origin=origin, tool="clang-tidy", key=_OPTIONS, value=()))  # pragma: no mutate
    return found


def _config_file(command: Command) -> list[str]:
    """The settings file a clang-tidy command line names (`--config-file=`), read in place of a `.clang-tidy`."""
    named = option_values(_command_options(command), "-config-file", "--config-file")
    return [joined(command.directory, named[-1])] if named else []


CLANG_TIDY_SETTINGS = SettingsReader(
    name="clang-tidy", files=(".clang-tidy",), read=_read_clang_tidy, named_by=_config_file, given_by=_given
)


def _clang_tidy_disabled(setting: Setting) -> Iterator[tuple[str, ...]]:
    """The checks `Checks` turns off: each `-name` glob, or all of them if `-*` is followed by no enabled glob. A
    `.clang-tidy` in a subfolder turns them off for that folder's files only (docs/rules.md section 7)."""
    if setting.key != "Checks":
        return
    # A command line's (upstream #792) holds for the whole of what it runs on, as a root `.clang-tidy`'s does.
    nested = PurePosixPath(setting.path).name == ".clang-tidy" and PurePosixPath(setting.path).parent != PurePosixPath()
    scope = (FILE, "**") if nested else (GLOBAL,)
    globs = check_globs(setting.value)
    for at, glob in enumerate(globs):
        if glob == "-*" and not any(not later.startswith("-") for later in globs[at + 1 :]):
            yield "*", *scope
        elif glob.startswith("-") and glob != "-*":
            yield glob.removeprefix("-"), *scope


# Which checks find bugs is policy, in policy/diagnostics.toml (upstream #440).
CLANG_TIDY_DISABLED = Disabler(tool="clang-tidy", settings="clang-tidy", disabled=_clang_tidy_disabled)
NOLINT = Marker(
    tool="clang-tidy",
    languages=C_FAMILY,
    pattern=re.compile(r"\bNOLINT(?:NEXTLINE|BEGIN)?\b(?:\((?P<codes>[^)]*)\))?(?P<reason>[^\n]*)"),
)
CPPCHECK_SUPPRESS = Marker(
    tool="cppcheck",
    languages=C_FAMILY,
    pattern=re.compile(r"cppcheck-suppress\s+(?P<codes>\S+)(?P<reason>[^\n]*)"),
)
PRAGMA_IGNORED = Marker(
    tool="compiler",
    languages=C_FAMILY,
    pattern=re.compile(
        # GCC and Clang's `ignored "-Wname"`; MSVC's `warning(disable : 4244 4267)`.
        r'#\s*pragma\s+(?:(?:GCC|clang)\s+diagnostic\s+ignored\s+"|warning\s*\(\s*disable\s*:\s*)(?P<codes>[^")]+)[")]'
        r"(?P<reason>[^\n]*)"
    ),
    prefix="-W",
)


def check_globs(checks: object) -> tuple[str, ...]:
    joined = ",".join(map(str, checks)) if isinstance(checks, tuple) else str(checks or "")
    return tuple(glob for glob in (part.strip() for part in joined.split(",")) if glob)


def is_enabled(name: str, globs: tuple[str, ...]) -> bool:
    """Whether `name` is enabled: the last glob matching it decides, as in clang-tidy."""
    decisions = (not glob.startswith("-") for glob in reversed(globs) if fnmatchcase(name, glob.removeprefix("-")))
    return next(decisions, False)


def _is_positive(value: object) -> bool:
    text = str(value).strip()
    return text.isdigit() and int(text) > 0


def _options(settings: Sequence[Setting]) -> Iterator[tuple[Setting, object, object]]:
    """(setting, key, value) per check option; `CheckOptions` is a mapping or a list of `key`/`value` pairs."""
    for setting in settings:
        if setting.key.startswith("CheckOptions."):
            yield setting, setting.key.removeprefix("CheckOptions."), setting.value
        elif setting.key == "CheckOptions" and isinstance(setting.value, tuple):
            pairs = (option for option in setting.value if isinstance(option, Mapping))
            yield from ((setting, option.get("key"), option.get("value")) for option in pairs)


def _thresholds(settings: Sequence[Setting]) -> list[Setting]:
    wanted = {f"{CLANG_TIDY_CHECK}.{name}" for name in LENGTH_THRESHOLDS}
    return [setting for setting, key, value in _options(settings) if key in wanted and _is_positive(value)]


def _function_size(facts: Facts) -> list[Setting]:
    """The settings of each `.clang-tidy`, or clang-tidy command line, enabling readability-function-size with a
    positive threshold. A command line giving only checks adds them to the root `.clang-tidy`'s (upstream #792)."""
    found: list[Setting] = []
    root = facts.settings("clang-tidy", paths=(".clang-tidy",))
    runs, named = facts.once(_runs), facts.once(_config_files)
    sources = _sources(facts.settings("clang-tidy"), runs)
    # A file counts where some run reads it: the one its command line names, else every `.clang-tidy` for a run whose
    # command line gives no settings.
    discovered = not runs or any(origin not in sources and origin not in named for origin in runs)
    for key, given in sources.items():
        if isinstance(key, str):
            if key in named.values() or (discovered and PurePosixPath(key).name == ".clang-tidy"):
                found += _limiting(given)
            continue
        own = any(setting.key.startswith(_OPTIONS) for setting in given)
        base = sources.get(named[key], ()) if key in named else root
        found += _limiting(given if own else (*base, *given))
    return found


def _limiting(settings: Sequence[Setting]) -> list[Setting]:
    """The checks and thresholds of `settings`, if they enable readability-function-size with a positive threshold."""
    checks = [setting for setting in settings if setting.key == "Checks"]
    globs = tuple(glob for setting in checks for glob in check_globs(setting.value))
    thresholds = _thresholds(settings)
    return [*checks, *thresholds] if is_enabled(CLANG_TIDY_CHECK, globs) and thresholds else []


def _config_files(facts: Facts) -> dict[Origin, str]:
    """The settings file each CI run of clang-tidy names, by its command (see `_runs`)."""
    runs = facts.once(_runs)
    return {
        origin: named[0]
        for found in facts.of(Command)
        if (named := _config_file(found)) and (origin := replace(found.origin, span=None)) in runs
    }


def _runs(facts: Facts) -> frozenset[Origin]:
    """Where CI runs clang-tidy (by command, without span)."""
    return frozenset(replace(found.origin, span=None) for found in facts.of(Command) if CLANG_TIDY.claims(found, facts))


def _sources(settings: Sequence[Setting], runs: frozenset[Origin]) -> dict[str | Origin, tuple[Setting, ...]]:
    """The settings of each file (by path) and each command line that runs clang-tidy (by origin)."""
    grouped: dict[str | Origin, list[Setting]] = {}
    for setting in settings:
        origin = replace(setting.origin, span=None)
        grouped.setdefault(origin if origin in runs else setting.path, []).append(setting)
    return {key: tuple(found) for key, found in grouped.items()}


FUNCTION_SIZE = limiter(
    name="clang-tidy's readability-function-size",
    languages=C_FAMILY,
    how="clang-tidy with readability-function-size and a LineThreshold in .clang-tidy",
    runs=CLANG_TIDY.claims,
    rule=Rule(
        describe=f"{CLANG_TIDY_CHECK} with a LineThreshold or StatementThreshold in .clang-tidy",
        enabled=_function_size,
        # Defaults: StatementThreshold 800, LineThreshold none.
        unlimited=unlimited(
            "clang-tidy", {f"{CLANG_TIDY_CHECK}.LineThreshold": None, f"{CLANG_TIDY_CHECK}.StatementThreshold": 800}
        ),
    ),
    reads=("CMake", "clang-tidy"),
)
FUNCTION_LENGTH_LIMITERS = (FUNCTION_SIZE, *function_length_limiters(C_FAMILY))
