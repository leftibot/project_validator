"""jscpd settings (`.jscpd.json`, a `--config` file, or package.json's `jscpd` key) and why a run cannot fail.

An `ignore` that matches every path leaves nothing to compare; with no threshold jscpd always exits 0 (upstream #477).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from emptyproof import policy_tables
from emptyproof.core import Detail
from emptyproof.facts import Command, ConfigurationFile, Facts, resolved
from emptyproof.facts.arguments import has_option, option_values, program
from emptyproof.facts.expansion import joined
from emptyproof.facts.settings import SettingsReader, json_settings
from emptyproof.facts.tools import BY_SETTINGS, runs_nothing

# Globs that match every path in fast-glob, which jscpd uses.
_EVERYTHING = frozenset({"**", "**/*", "**/**", "**/*.*"})
# jscpd on a command line, optionally with a version (`jscpd@4.3.0`).
_JSCPD = re.compile(r"jscpd(?:@\S+)?")


def arguments(command: Command) -> tuple[str, ...] | None:
    """The words of `command` from jscpd on; None if it does not run jscpd (`echo jscpd` does not)."""
    words = resolved(command)
    if runs_nothing(command):
        return None
    return next((words[at:] for at, word in enumerate(words) if _JSCPD.fullmatch(program((word,)))), None)


def _configurations(command: Command) -> list[str]:
    """The settings files a jscpd command names with `--config`, relative to the project."""
    argv = arguments(command)
    return [joined(command.directory, path) for path in option_values(argv, "--config", "-c")] if argv else []


JSCPD_SETTINGS = SettingsReader(
    name="jscpd",
    files=(".jscpd.json",),
    read=lambda path, text: json_settings("jscpd", path, text),
    named_by=_configurations,
)
JSCPD_IN_PACKAGE_JSON = SettingsReader(
    name="package.json jscpd",
    files=("package.json",),
    read=lambda path, text: json_settings("jscpd", path, text, "jscpd"),
)


def ignores_everything(facts: Facts) -> str:
    """Why jscpd compares nothing (its `ignore` matches every path); else ""."""
    for setting in facts.settings("jscpd"):
        patterns = setting.value if isinstance(setting.value, tuple) else (setting.value,)
        if setting.key == "ignore" and _EVERYTHING & {str(pattern) for pattern in patterns}:
            said = f"{BY_SETTINGS}ignore every file: {setting.path} ignore: {', '.join(map(str, patterns))}"
            return Detail.at(said, setting.origin)
    return ""


def cannot_fail(facts: Facts, command: Command) -> str:
    """Why the jscpd run `command` can't fail CI: limits too high to catch anything, or no threshold at all; else ""
    (upstream #477).

    The limits are policy/thresholds.toml's `copy_paste`.
    """
    table = policy_tables.load("thresholds")["copy_paste"]
    runs = [argv] if (argv := arguments(command)) else []
    if _unread(facts, command):
        return _past_limits(facts, runs, table)
    return _past_limits(facts, runs, table) or _ungated(facts, runs, table)


def _unread(facts: Facts, command: Command) -> bool:
    """Whether the jscpd run names a missing configuration; jscpd then fails on any finding (super-linter supplies one
    with threshold 0, see `tools.super_linter`)."""
    read = {found.path for found in facts.of(ConfigurationFile) if found.reader == JSCPD_SETTINGS.name}
    return any(path not in read for path in _configurations(command))


def _past_limits(facts: Facts, runs: list[tuple[str, ...]], table: Mapping[str, Any]) -> str:
    """Why jscpd's settings or the options of a run let everything through; else ""."""
    limits = {
        "threshold": table["no_threshold_from"],
        "minLines": table["no_clone_from_lines"],
        "minTokens": table["no_clone_from_tokens"],
    }
    for setting in facts.settings("jscpd"):
        least = limits.get(setting.key)
        if least is not None and isinstance(setting.value, int | float) and setting.value >= least:
            said = f"its settings let everything through: {setting.path} {setting.key}: {setting.value}"
            return Detail.at(said, setting.origin)
    for option, key in table["options"].items():
        least = limits[key]
        given = (value for argv in runs for value in option_values(argv, option))
        if past := next((value for value in given if _number(value) >= least), None):
            return f"its options let everything through: {option} {past}"
    return ""


def _number(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        return float("-inf")


def _ungated(facts: Facts, runs: list[tuple[str, ...]], table: Mapping[str, Any]) -> str:
    """Why jscpd always exits 0: CI runs it, but no setting or option gives it a gate; else ""."""
    gates, no_gate = table["gates"], table["no_gate"]
    if not runs or any(_gated(argv, gates, no_gate) for argv in runs):
        return ""
    settings = facts.settings("jscpd")
    if any(found.key.split(".")[0] in gates and str(found.value) != no_gate.get(found.key) for found in settings):
        return ""
    return "it has no threshold, so it exits 0 whatever it finds"


def _gated(argv: tuple[str, ...], gates: Mapping[str, list[str]], no_gate: Mapping[str, str]) -> bool:
    """Whether a jscpd command line sets one of the `gates` to a gating value."""
    return any(
        has_option(argv, *options) and no_gate.get(key) not in option_values(argv, *options)
        for key, options in gates.items()
        if options
    )


__all__ = ["JSCPD_IN_PACKAGE_JSON", "JSCPD_SETTINGS", "arguments", "cannot_fail", "ignores_everything"]
