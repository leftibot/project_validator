"""mise: the tasks `mise run <task> [argument ...]` runs, dependencies first (CPM.cmake, upstream #486).

A task in mise.toml's `[tasks]` is a command, or a table with `run` (one or more commands), `depends` and `dir`
(relative to the configuration). A file task is a script in mise-tasks/ or .mise/tasks/ (`fmt:check` is
`mise-tasks/fmt/check`). Arguments after the task name are appended to its commands; an undefined task is unknown.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping

from project_validator.build_systems.task_runners import dependencies_first, runner_words
from project_validator.core import Context
from project_validator.facts import Command, Origin, Unknown, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.expansion import CommandExpander, Expansion, Launched, Script, found_at, inside, joined
from project_validator.facts.manifests import Unreadable, read_toml, table_at
from project_validator.facts.shell import quoted

_CONFIGURATIONS = ("mise.toml", ".mise.toml", ".config/mise.toml", ".config/mise/config.toml", "mise/config.toml")
_FILE_TASKS = ("mise-tasks", ".mise/tasks", "mise/tasks", ".config/mise/tasks")
_WITH_VALUES = frozenset({"-C", "--cd", "-E", "--env", "-j", "--jobs", "--output", "-o", "--timeout"})

type Tasks = Mapping[str, object]


def _tasks(context: Context, path: str | None) -> Tasks | Unreadable:
    """The `[tasks]` of a configuration."""
    if path is None:
        return {}
    document = read_toml(context.project.read_text(path))
    return document if isinstance(document, Unreadable) else table_at(document, "tasks")


def _listed(value: object) -> list[str]:
    entries = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [entry for entry in entries if isinstance(entry, str)]


def _task(tasks: Tasks, name: str) -> Mapping[str, object]:
    """A task as a table: a bare command is its `run`."""
    found = tasks[name]
    return found if isinstance(found, Mapping) else {"run": found}


def _run(tasks: Tasks, path: str, name: str, given: list[str]) -> Iterator[Script]:
    """A task defined in a configuration, after its dependencies, each once."""

    def body(name: str, given: list[str]) -> Iterator[Script]:
        return _body(_task(tasks, name), path, name, given)

    return dependencies_first(
        name,
        given,
        known=tasks,
        dependencies=lambda found: _listed(_task(tasks, found).get("depends")),
        run=body,
        visited=set(),
    )


def _body(task: Mapping[str, object], path: str, name: str, given: list[str]) -> Iterator[Script]:
    """A task's own commands, in its directory, with the arguments `given` appended."""
    home, directory = posixpath.dirname(path) or None, task.get("dir")
    where = joined(home, directory) if isinstance(directory, str) else home or "."
    origin = Origin(path=path, at=("tasks", name))
    for line in _listed(task.get("run")):
        yield Script(text=" ".join((line, *(quoted(word) for word in given))), origin=origin, directory=where)


def _file_task(context: Context, command: Command, name: str, given: list[str]) -> Launched | None:
    """A file task: the script it names in a task directory."""
    relative = name.replace(":", "/")
    found = found_at(context, command.directory, [f"{directory}/{relative}" for directory in _FILE_TASKS])
    return None if found is None else Launched(argv=(found, *given))


def _mise_run(command: Command, context: Context) -> Iterator[Expansion] | None:
    argv = resolved(command)
    if not starts_with(argv, ("mise", "run"), ("mise", "r")) or not inside(context, command.directory):
        return None
    words, _ = runner_words(argv[2:], _WITH_VALUES)
    if not words:
        return None
    path = found_at(context, command.directory, _CONFIGURATIONS)
    tasks = _tasks(context, path)
    if isinstance(tasks, Unreadable):
        return iter((tasks.unknown(str(path), f"the mise task {words[0]}"),))
    if words[0] in tasks and path is not None:
        return _run(tasks, path, words[0], words[1:])
    if (launched := _file_task(context, command, words[0], words[1:])) is not None:
        return iter((launched,))
    reason = "no mise configuration or task directory defines it"
    return iter((Unknown(origin=command.origin, subject=f"the mise task {words[0]}", reason=reason),))


MISE_TASKS = CommandExpander(name="mise tasks", expand=_mise_run)
