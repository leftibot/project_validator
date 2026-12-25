"""pixi: the tasks `pixi run <task> [argument ...]` runs, dependencies first, or else the program it runs in the
project's environment (`pixi run pytest`).

Tasks live in `[tasks]` of pixi.toml (or `[tool.pixi.tasks]`), `[feature.<name>.tasks]` or
`[target.<platform>.tasks]`. A task is a command, or a table with `cmd`, `depends-on`, `cwd` (from the manifest's
directory) and `args`, which command-line arguments fill and `{{ name }}` interpolates. A task without `args` gets
the arguments appended. A task with an unset argument is unknown.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping

from project_validator.build_systems.task_runners import (
    PIXI_INTERPOLATION,
    dependencies_first,
    interpolated,
    nearest_up,
    runner_words,
)
from project_validator.core import Context
from project_validator.facts import Command, Origin, Unknown, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.expansion import CommandExpander, Expansion, Launched, Script, found_at, inside, joined
from project_validator.facts.manifests import Unreadable, read_toml, table_at
from project_validator.facts.shell import quoted

_MANIFESTS = ("pixi.toml", "pyproject.toml")
_WITH_VALUES = frozenset({"-e", "--environment", "--manifest-path", "--color", "--executable"})

type Tasks = dict[str, Mapping[str, object]]


def _task(value: object) -> Mapping[str, object] | None:
    """A task as a table: a command alone is its `cmd`."""
    if isinstance(value, (str, list)):
        return {"cmd": value}
    return value if isinstance(value, Mapping) else None


def parse_tasks(path: str, text: str) -> Tasks | Unreadable:
    """The tasks of a pixi manifest, then each feature's and platform's (first definition wins)."""
    document: Mapping[str, object] | Unreadable = read_toml(text)
    if isinstance(document, Unreadable):
        return document
    if path.endswith("pyproject.toml"):
        document = table_at(document, "tool", "pixi")
    scopes = [document, *table_at(document, "feature").values()]
    tables = [table for scope in scopes for table in (scope, *table_at(scope, "target").values())]
    tasks: Tasks = {}
    for table in tables:
        for name, value in table_at(table, "tasks").items():
            if (task := _task(value)) is not None:
                tasks.setdefault(name, task)
    return tasks


def _manifest(context: Context, command: Command, named: str | None) -> str | None:
    """The named manifest, or the first pixi.toml (or pyproject.toml with pixi's table) where pixi runs or above."""
    if named:
        return found_at(context, command.directory, [named])

    def of_pixi(found: str) -> bool:
        return posixpath.basename(found) == "pixi.toml" or "[tool.pixi" in context.project.read_text(found)

    return nearest_up(context, command.directory and posixpath.normpath(command.directory), _MANIFESTS, of_pixi)


def _argument(declared: object) -> tuple[str, str | None] | None:
    """An `args` entry's name and default: `"name"`, or `{ arg = "name", default = "value" }`."""
    if isinstance(declared, str):
        return declared, None
    if isinstance(declared, Mapping) and isinstance(name := declared.get("arg"), str):
        default = declared.get("default")
        return name, default if isinstance(default, str) else None
    return None


def _arguments(task: Mapping[str, object], given: list[str]) -> dict[str, str | None] | None:
    """The values of the task's `args`, given ones then defaults; None for a task without args."""
    declared = task.get("args")
    if not isinstance(declared, list):
        return None
    arguments = [found for entry in declared if (found := _argument(entry)) is not None]
    return {name: given[index] if index < len(given) else default for index, (name, default) in enumerate(arguments)}


def _command(task: Mapping[str, object], given: list[str]) -> str | None:
    """The task's command with its arguments; "" for an alias without one, None when an argument is unset."""
    cmd = task.get("cmd")
    if isinstance(cmd, list):
        cmd = " ".join(word for word in cmd if isinstance(word, str))
    if not isinstance(cmd, str):
        return ""
    values = _arguments(task, given)
    if values is None:
        return " ".join((cmd, *(quoted(word) for word in given)))
    return interpolated(cmd, values, PIXI_INTERPOLATION)


def _dependency(entry: object) -> str | None:
    """A `depends-on` entry's task: `"name"`, or `{ task = "name", args = [...] }` (whose args are not read)."""
    if isinstance(entry, Mapping):
        entry = entry.get("task")
    return entry if isinstance(entry, str) else None


def _dependencies(task: Mapping[str, object]) -> list[str]:
    found = task.get("depends-on", task.get("depends_on", []))
    entries = [found] if isinstance(found, str) else found if isinstance(found, list) else []
    return [name for entry in entries if (name := _dependency(entry)) is not None]


def _run(tasks: Tasks, path: str, name: str, given: list[str]) -> Iterator[Script | Unknown]:
    """A task, after its dependencies, each once."""

    def body(name: str, given: list[str]) -> Iterator[Script | Unknown]:
        return _body(tasks[name], path, name, given)

    return dependencies_first(
        name, given, known=tasks, dependencies=lambda found: _dependencies(tasks[found]), run=body, visited=set()
    )


def _body(task: Mapping[str, object], path: str, name: str, given: list[str]) -> Iterator[Script | Unknown]:
    """A task's own command, in its directory."""
    text = _command(task, given)
    origin = Origin(path=path, at=("tasks", name))
    if text is None:
        yield Unknown(origin=origin, subject=f"the pixi task {name}", reason="an argument it interpolates is not set")
    elif text:
        # A task runs in the manifest's directory, or in its `cwd` from there.
        cwd, home = task.get("cwd"), posixpath.dirname(path) or None
        yield Script(text=text, origin=origin, directory=joined(home, cwd) if isinstance(cwd, str) else home or ".")


def _pixi_run(command: Command, context: Context) -> Iterator[Expansion] | None:
    argv = resolved(command)
    if not starts_with(argv, ("pixi", "run")) or not inside(context, command.directory):
        return None
    words, options = runner_words(argv[2:], _WITH_VALUES)
    named = options.get("--manifest-path")
    if not words:
        return None
    path = _manifest(context, command, named)
    tasks = parse_tasks(path, context.project.read_text(path)) if path else {}
    if isinstance(tasks, Unreadable):
        return iter((tasks.unknown(str(path), f"the pixi task {words[0]}"),))
    if words[0] not in tasks:
        return iter((Launched(argv=tuple(words)),))  # a program, run in the environment
    return _run(tasks, str(path), words[0], words[1:])


PIXI_TASKS = CommandExpander(name="pixi tasks", expand=_pixi_run)
