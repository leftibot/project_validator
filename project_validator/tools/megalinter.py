"""MegaLinter (action, Docker image or `mega-linter-runner`): one step running many linters (upstream #486).

Settings come from `.mega-linter.yml` (or `MEGALINTER_CONFIG`), the step's environment, or the runner's `-e`. Of the
linters the flavor's image holds (`policy/megalinter.toml`), MegaLinter runs, as `Linter.manage_activation` does:
those `ENABLE_LINTERS` names (unless also in `DISABLE_LINTERS` with `ENABLE_DISABLE_LINTERS_PRIORITY` DISABLE); not
those in `DISABLE_LINTERS` or of a descriptor (`CPP`) in `DISABLE`; those of a descriptor in `ENABLE`; then as
`VALIDATE_<linter>` / `VALIDATE_<descriptor>` say. Others run only when no `ENABLE`, `ENABLE_LINTERS` or true
`VALIDATE_<…>` is set.

Findings fail the step unless reports-only is set: `DISABLE_ERRORS`, formatters (unless `FORMATTERS_DISABLE_ERRORS`
is false), `DISABLE_ERRORS_LINTERS`, linters missing from `ENABLE_ERRORS_LINTERS`, `<linter>_DISABLE_ERRORS`,
`<descriptor>_DISABLE_ERRORS`.

Each linter becomes the command MegaLinter runs, judged like that tool's own run, over its descriptor's files
(`policy/linter_files.toml`) filtered by the `…FILTER_REGEX_INCLUDE` / `…_EXCLUDE` settings (upstream #565).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from functools import partial

from project_validator import policy_tables, yaml_support
from project_validator.core import Context
from project_validator.facts import Command, Origin, Selection, Unknown
from project_validator.facts.arguments import option_values
from project_validator.facts.expansion import (
    ENVIRONMENT_INPUT,
    Action,
    CommandExpander,
    Expansion,
    Script,
    UnreadableInput,
    found_at,
)
from project_validator.facts.shell import command_line
from project_validator.tools.linter_files import MEGALINTER_FILES, selection
from project_validator.yaml_support import scalar

_TABLE = policy_tables.load("megalinter")
# MegaLinter's linters that a tool here knows, by MegaLinter's name, with the command each runs.
LINTERS: Mapping[str, tuple[str, ...]] = {name: tuple(spec["runs"]) for name, spec in _TABLE["linters"].items()}
# The linters MegaLinter counts as formatters.
FORMATTERS = frozenset(name for name, spec in _TABLE["linters"].items() if spec.get("formatter"))
# The linters each flavor's image holds; the image without a flavor holds them all.
FLAVORS: Mapping[str, frozenset[str]] = {name: frozenset(linters) for name, linters in _TABLE["flavors"].items()}
_ALL = "all"
_RUNNER = "mega-linter-runner"
# MegaLinter's configuration files, in search order, when MEGALINTER_CONFIG names none (`megalinter/config.py`).
_CONFIGURATIONS = (
    ".mega-linter.yml",
    ".megalinter.yml",
    ".mega-linter.yaml",
    ".megalinter.yaml",
    ".config/mega-linter.yml",
    ".config/megalinter.yml",
    ".config/mega-linter.yaml",
    ".config/megalinter.yaml",
    ".config/.mega-linter.yml",
    ".config/.megalinter.yml",
    ".config/.mega-linter.yaml",
    ".config/.megalinter.yaml",
)
# The names MegaLinter's action has had.
_OWNERS = ("oxsecurity/megalinter", "megalinter/megalinter", "nvuillam/mega-linter")
# Environment settings that decide which linters run and which fail the step.
_SETTING = re.compile(
    r"(?:ENABLE|DISABLE|VALIDATE|FORMATTERS|MEGALINTER_CONFIG|EXTENDS)\w*|\w+_DISABLE_ERRORS\w*|(?:\w+_)?FILTER_REGEX_\w+"
)
_SUBJECT = "the linters MegaLinter runs"

type _Settings = Mapping[str, object]


def _text(settings: _Settings, name: str, default: str = "") -> str:
    value = settings.get(name, default)
    return scalar(value)


def _names(settings: _Settings, name: str) -> list[str]:
    """A setting that lists names: a YAML list, or names separated by commas."""
    value = settings.get(name)
    if isinstance(value, list):
        return [str(item) for item in value]
    return [found.strip() for found in str(value).split(",")] if value is not None else []


def _validated(settings: _Settings, name: str) -> bool | None:
    """What `VALIDATE_<linter>` / `VALIDATE_<descriptor>` say, false winning; None if neither is set."""
    said = {_text(settings, f"VALIDATE_{key}") for key in (name, name.partition("_")[0])}
    return False if "false" in said else True if "true" in said else None


def _active(settings: _Settings, name: str, default: bool) -> bool:
    """Whether MegaLinter runs the linter `name` (see the module docstring)."""
    descriptor = name.partition("_")[0]
    disabled = name in _names(settings, "DISABLE_LINTERS")
    if name in _names(settings, "ENABLE_LINTERS"):
        return not disabled or _text(settings, "ENABLE_DISABLE_LINTERS_PRIORITY").upper() != "DISABLE"
    if disabled or descriptor in _names(settings, "DISABLE"):
        return False
    if descriptor in _names(settings, "ENABLE"):
        return True
    validated = _validated(settings, name)
    return default if validated is None else validated


def _by_default(settings: _Settings) -> bool:
    """Whether unnamed linters run: not when any linter is enabled explicitly."""
    validating = any(key.startswith("VALIDATE_") and _text(settings, key) == "true" for key in settings)
    return not (_names(settings, "ENABLE") or _names(settings, "ENABLE_LINTERS") or validating)


def _reports_only(settings: _Settings, name: str) -> str:
    """The setting that makes `name`'s findings report-only; "" if they fail the step."""
    if settings.get(f"{name}_DISABLE_ERRORS_IF_LESS_THAN") is not None:
        return ""
    if name in _names(settings, "DISABLE_ERRORS_LINTERS"):
        return "DISABLE_ERRORS_LINTERS"
    if enabled := _names(settings, "ENABLE_ERRORS_LINTERS"):
        return "" if name in enabled else "ENABLE_ERRORS_LINTERS"
    for key in (name, name.partition("_")[0]):
        if (said := _text(settings, f"{key}_DISABLE_ERRORS")) in ("true", "false"):
            return f"{key}_DISABLE_ERRORS" if said == "true" else ""
    if name in FORMATTERS and _text(settings, "FORMATTERS_DISABLE_ERRORS", "true") != "false":
        return "FORMATTERS_DISABLE_ERRORS"
    return "DISABLE_ERRORS" if _text(settings, "DISABLE_ERRORS") == "true" else ""


def _advisory(settings: _Settings, name: str) -> str:
    reason = _reports_only(settings, name)
    return f"MegaLinter only reports its findings ({reason})" if reason else ""


def _given(command: Command) -> dict[str, str]:
    """The settings the runner's command line gives (`-e NAME=value`, `--env NAME=value`)."""
    pairs = (value.partition("=") for value in option_values(command.argv, "-e", "--env"))
    return {name: value for name, equals, value in pairs if equals}


def _configuration(
    command: Command, context: Context, given: Mapping[str, str]
) -> tuple[str | None, _Settings] | Unknown:
    """MegaLinter's configuration file and settings (None, {} if there is none), or why they are unknown."""
    named = given.get("MEGALINTER_CONFIG")
    if named and named.startswith("https://"):
        return _unknown(command, f"its configuration {named} is not read")
    path = found_at(context, command.directory, [named] if named else _CONFIGURATIONS)
    if path is None:
        return None, {}
    try:
        settings = yaml_support.load(context.project.read_text(path))
    except yaml_support.YamlError as error:
        return _unknown(command, f"{path} does not parse ({error})")
    if settings is not None and not isinstance(settings, Mapping):
        return _unknown(command, f"{path} is not a mapping")
    return path, {str(key): value for key, value in (settings or {}).items()}


def _unknown(command: Command, reason: str) -> Unknown:
    return Unknown(origin=command.origin, subject=_SUBJECT, reason=reason)


def _linters(command: Command, context: Context) -> Iterator[Expansion] | None:
    """`mega-linter-runner [--flavor F] [-e NAME=value …]` expanded into the linters it runs."""
    if command.argv[:1] != (_RUNNER,):
        return None
    flavor = next(iter(option_values(command.argv, "-f", "--flavor")), _ALL)
    if flavor != _ALL and flavor not in FLAVORS:
        return iter((_unknown(command, f"its flavor {flavor} is not one MegaLinter 10 has"),))
    given = _given(command)
    found = _configuration(command, context, given)
    if isinstance(found, Unknown):
        return iter((found,))
    path, settings = found[0], {**found[1], **given}
    if "EXTENDS" in settings:
        return iter((_unknown(command, f"{path} extends a configuration that is not read"),))
    try:
        selected = _chosen(settings, FLAVORS.get(flavor, LINTERS.keys()))
    except UnreadableInput as error:
        return iter((_unknown(command, str(error)),))
    return _scripts(command, path, settings, selected)


def _scripts(
    command: Command, path: str | None, settings: _Settings, selected: Mapping[str, tuple[Selection, Selection]]
) -> Iterator[Script]:
    """Each `selected` linter as a script over its files; with no configuration file, inline in the command."""
    origin = command.origin if path is None else Origin(path=path)
    for name, (included, excluded) in selected.items():
        text = command_line(LINTERS[name])
        advisory = _advisory(settings, name)
        yield Script(
            text=text, origin=origin, inline=path is None, advisory=advisory, included=included, excluded=excluded
        )


def _chosen(settings: _Settings, held: Iterable[str]) -> dict[str, tuple[Selection, Selection]]:
    """The linters MegaLinter runs of those `held`, each with its files."""
    default, chosen = _by_default(settings), frozenset(held)
    return {name: _files(settings, name) for name in LINTERS if name in chosen and _active(settings, name, default)}


def _files(settings: _Settings, name: str) -> tuple[Selection, Selection]:
    """The files of `name`'s kind that the filters leave (see the module docstring)."""
    keys = [f"{key}FILTER_REGEX_" for key in ("", f"{name.partition('_')[0]}_", f"{name}_")]
    return selection(
        MEGALINTER_FILES.get(name),
        include=[(f"{key}INCLUDE", _text(settings, f"{key}INCLUDE")) for key in keys],
        exclude=[(f"{key}EXCLUDE", _text(settings, f"{key}EXCLUDE")) for key in keys],
    )


MEGALINTER = CommandExpander(name="MegaLinter", expand=_linters)


def _runner(flavor: str, inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """The action or image of `flavor` as a runner command, with its environment's settings."""
    settings = (
        ("-e", f"{name.removeprefix(ENVIRONMENT_INPUT)}={value}")
        for name, value in inputs.items()
        if name.startswith(ENVIRONMENT_INPUT) and _SETTING.fullmatch(name.removeprefix(ENVIRONMENT_INPUT))
    )
    return ((_RUNNER, "--flavor", flavor, *(word for pair in settings for word in pair)),)


# Each flavor's action and image, under every name MegaLinter has had.
MEGALINTER_ACTIONS = tuple(
    Action(name=name, runs=partial(_runner, flavor), environment=True)
    for flavor in (_ALL, *FLAVORS)
    for name in (
        *(f"{owner}{'' if flavor == _ALL else f'/flavors/{flavor}'}" for owner in _OWNERS),
        f"docker://oxsecurity/megalinter{'' if flavor == _ALL else f'-{flavor}'}",
    )
)
