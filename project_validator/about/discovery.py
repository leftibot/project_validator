"""You could also use (docs/rules.md section 4): tools for practices no check asks for that CI runs none of, from
`policy/could_also_use.toml`. Shown to help a developer learn what exists; nothing here affects the score."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from fnmatch import fnmatchcase
from typing import Any

from project_validator import policy_tables
from project_validator.about.detail import Detail
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import program
from project_validator.facts.dependencies import Declared
from project_validator.facts.practices import command_text
from project_validator.facts.structure import SourceFile
from project_validator.facts.suppressions import Suppressions


def _ran(facts: Facts) -> set[str]:
    """Each program CI runs, and each pre-commit hook id (a hook's argv is its id)."""
    found: set[str] = set()
    for command in _gating(facts):
        argv = resolved(command)
        if argv:
            found |= {argv[0], program(argv)}
    return found


def _gating(facts: Facts) -> Iterator[Command]:
    # Commands only on developers' machines, or unable to fail CI, don't count: the practice is still worth suggesting.
    return (command for command in facts.of(Command) if not command.advisory)


def _done(entry: Mapping[str, Any], facts: Facts, ran: set[str]) -> bool:
    """Whether CI runs one of the entry's tools, or a command line (with its environment) matching its `runs`."""
    if set(entry["tools"]) & ran:
        return True
    runs: str = entry.get("runs", "")
    return bool(runs) and any(re.search(runs, command_text(command)) for command in _gating(facts))


def _wanted(entry: Mapping[str, Any], facts: Facts, paths: list[str]) -> bool:
    """Whether the project has the files the entry needs (`when`) and, if it names any, one of its `manager`'s
    `dependencies` or a code suppression of one of its `suppressed` rules."""
    when = entry.get("when", [])
    if when and not any(fnmatchcase(path, glob) for path in paths for glob in when):
        return False
    dependencies, suppressed = set(entry.get("dependencies", [])), set(entry.get("suppressed", []))
    if not (dependencies or suppressed):
        return True
    declared = (
        name
        for found in facts.of(Declared)
        if found.manager == entry.get("manager", found.manager)
        for name in (*(found.direct or ()), *found.development)
    )
    rules = {rule for found in facts.of(Suppressions) for each in found.found for rule in each.rules}
    return bool(dependencies & set(declared)) or bool(suppressed & rules)


def discovery(facts: Facts) -> Iterator[Detail]:
    """One detail per practice whose files the project has and whose tools CI runs none of."""
    ran, paths = _ran(facts), [source.path for source in facts.of(SourceFile)]
    if not paths:
        return  # nothing to apply them to
    for entry in policy_tables.load("could_also_use")["tool"]:
        if _done(entry, facts, ran) or not _wanted(entry, facts, paths):
            continue
        text = f"{entry['how']}: {entry['why']}"
        yield Detail(group="You could also use", subject=entry["practice"], text=text, data={"how": entry["how"]})


__all__ = ["discovery"]
