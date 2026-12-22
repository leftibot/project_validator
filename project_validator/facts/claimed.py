"""The runs of tools that check the repository as one (secret scanners, CI linters, file checkers), claimed by argv.

Such a tool reads no language, so it makes no `ToolRun`: a `repository_check`'s question asks for its runs here. A
CI command counts unless it runs nothing, checks nothing or runs only under a requirement the checkout does not
settle; a pre-commit hook counts even where CI does not run it.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from project_validator.evidence import PRE_COMMIT_CONFIGURATION
from project_validator.facts import Command, Facts
from project_validator.facts.local import LocalRun
from project_validator.facts.tools import Tool, advisory_of, checks_nothing, claimed_by, runs_nothing, tools_for


@dataclass(frozen=True, slots=True)
class Claimed:
    """A run of `tool` providing `levels` of an aspect; `advisory` says why it cannot fail CI, else ""."""

    tool: str
    levels: frozenset[str]
    advisory: str = ""


def _hook(command: Command) -> bool:
    """Whether local automation runs `command` as a pre-commit hook."""
    return any(origin.path in PRE_COMMIT_CONFIGURATION for origin in (command.origin, *command.via))


def _commands(facts: Facts) -> Iterator[tuple[Command, str]]:
    """Each command that may run a tool, with why it cannot fail CI: a pre-commit hook no CI runs runs only on
    developers' machines (#809)."""
    for command in facts.of(Command):
        # Only a compiler's inputs are read in the facts, and no compiler provides an aspect.
        idle = checks_nothing(command, facts)  # pragma: no mutate (see above)
        if not runs_nothing(command) and not idle and not command.requires:
            yield command, advisory_of(command)
    for found in facts.of(LocalRun):
        if _hook(found.command) and not runs_nothing(found.command):
            yield found.command, advisory_of(found.command)


def claimed(facts: Facts, aspect: str) -> tuple[Claimed, ...]:
    """The runs of the known tools providing `aspect`, once each, in the order the tools are known."""
    tools: tuple[Tool, ...] = tools_for(aspect)
    commands = tuple(_commands(facts))
    found = (
        Claimed(tool.name, frozenset(run.provides.get(aspect, ())), why or run.advisory)
        for tool in tools
        for command, why in commands
        if (run := claimed_by(tool, command, facts)) is not None and run.provides.get(aspect)
    )
    return tuple(dict.fromkeys(found))


def running(runs: tuple[Claimed, ...], level: str | None = None) -> tuple[str, ...]:
    """The tools of `runs` that can fail CI (providing `level`, if given), once each."""
    return tuple(dict.fromkeys(run.tool for run in runs if not run.advisory and (level is None or level in run.levels)))


def advised(runs: tuple[Claimed, ...], level: str | None = None) -> tuple[tuple[str, str], ...]:
    """The tools of `runs` that run only where they cannot fail CI (providing `level`, if given), each with why."""
    gating = set(running(runs, level))
    return tuple(
        dict.fromkeys(
            (run.tool, run.advisory)
            for run in runs
            if run.advisory and run.tool not in gating and (level is None or level in run.levels)
        )
    )


__all__ = ["Claimed", "advised", "claimed", "running"]
