"""npm-run-all (`npm-run-all`, `run-s`, `run-p`; npm-run-all2 adds `npm-run-all2`) runs package scripts by name or by
pattern (upstream #735). From its `docs/npm-run-all.md`, `bin/common/parse-cli-args.js` and `lib/match-tasks.js`:

- `npm-run-all clean lint` "is same as `npm run clean && npm run lint`".
- In a pattern `*` is anything within a `:` segment, and a segment `**` is any segments (`watch:*`, `watch:**`).
- What follows a space in a quoted task is given to each script it runs (`"build:* -- --watch"`).
- A name that is no script stops the run before a task starts; a pattern may match none.
- The words after a bare `--` fill the tasks' placeholders (`{1}`, `{@}`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from project_validator.ecosystems.javascript import JS_LANGUAGES, PACKAGE_JSON, _scripts_in
from project_validator.facts import Command, Unknown, resolved
from project_validator.facts.arguments import before_separator, positional, program
from project_validator.facts.expansion import CommandExpander, Expansion, Script, joined
from project_validator.facts.manifests import Unreadable
from project_validator.facts.shell import command_line, split_words

if TYPE_CHECKING:
    from project_validator.core import Context

_PROGRAMS = frozenset({"npm-run-all", "npm-run-all2", "run-s", "run-p"})
_VALUE_OPTIONS = frozenset({"--max-parallel", "--npm-path", "--color-mode"})
# `-r`, alone or among joined letters (`-pr`): the first task to pass ends the others.
_RACE = re.compile(r"--race|-[clnpsx]*r[clnprsx]*")
# A placeholder, or a pattern of picomatch's other than `*` and `**`.
_UNREAD = re.compile(r"^!|[?\[{(\\]")
# npm's own, allowed where no script has the name.
_BUILT_IN = frozenset({"restart", "env"})
# In an escaped pattern: a segment that is `**`, and any other run of `*`.
_ANY_SEGMENTS = re.compile(r"(?<![^:])\\\*\\\*(?![^:])")
_STARS = re.compile(r"(?:\\\*)+")


def _matching(name: str, scripts: Mapping[str, str]) -> list[str] | None:
    """The scripts task `name` runs; None if it is a name no script has, which stops the run."""
    if "*" not in name:
        return [name] if name in scripts or name in _BUILT_IN else None
    pattern = re.compile(_STARS.sub("[^:]*", _ANY_SEGMENTS.sub(".*", re.escape(name))))
    return [script for script in scripts if pattern.fullmatch(script)]


def _lines(tasks: list[str], scripts: Mapping[str, str]) -> list[str] | None:
    """`npm run`, once for each script the `tasks` run, with the arguments its task gives it; None when a name is no
    script."""
    lines: list[str] = []
    for task in tasks:
        name, _, given = task.strip().partition(" ")
        if (matching := _matching(name, scripts)) is None:
            return None
        lines += (command_line(("npm", "run", script, *split_words(given))) for script in matching)
    return lines


def _run_all(command: Command, context: Context) -> list[Expansion] | None:
    """The package scripts npm-run-all runs, each as `npm run` runs it. Unknown for JavaScript and TypeScript where the
    files do not settle what runs to its end: a race, a placeholder, another pattern."""
    argv = resolved(command)
    if (name := program(argv)) not in _PROGRAMS:
        return None
    given = before_separator(argv)
    tasks, subject = positional(given, _VALUE_OPTIONS)[0], f"the scripts {name} runs"
    path = joined(command.directory, PACKAGE_JSON)
    if isinstance(scripts := _scripts_in(context, path), Unreadable):
        return [scripts.unknown(path, subject)]
    unread = next((task for task in tasks if _UNREAD.search(task)), None)
    if unread is not None or any(_RACE.fullmatch(word) for word in given):
        reason = (
            "with --race the first task to pass ends the others"
            if unread is None
            else f"the task {unread} has a placeholder or a pattern other than * and **"
        )
        return [Unknown(origin=command.origin, subject=subject, reason=reason, languages=JS_LANGUAGES)]
    # Inline: `npm run lint` is no shorter than `run-s lint` (see `expansion._followed`). Each is one command, which
    # npm-run-all starts without a shell.
    lines = _lines(tasks, scripts) or ()
    return [Script(text=line, origin=command.origin, inline=True) for line in lines]


RUN_ALL = CommandExpander(name="npm-run-all tasks", expand=_run_all)
