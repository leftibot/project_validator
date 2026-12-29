"""Cake (`build.cake`) .NET build scripts, run by target (upstream #482).

A target runs its dependencies (`.IsDependentOn`), then itself. Aliases that run a .NET command are read as that
command; the rest of a task's C# is not read.
"""

from __future__ import annotations

import re

from emptyproof.core import Context
from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.arguments import positional, starts_with
from emptyproof.facts.expansion import CommandExpander, Expansion, Invocation, joined, launcher

# `dotnet tool run dotnet-cake`: a local tool runs as its own command.
DOTNET_TOOL_RUN = launcher("dotnet tool run", (("dotnet", "tool", "run"),))

# Cake.Tool, global or local; bare `cake` is also CoffeeScript's build tool.
_CAKE = (("dotnet-cake",), ("dotnet", "cake"))
_SCRIPT = "build.cake"
_OPTIONS = frozenset({"--target", "-t", "--script"})
_TASK = re.compile(r"\bTask\(\s*\"([^\"]+)\"\s*\)")
_DEPENDENCY = re.compile(r"\.IsDependentOn\(\s*\"([^\"]+)\"\s*\)")
_DEFAULT_TARGET = re.compile(r"\bArgument(?:<\w+>)?\(\s*\"target\"\s*,\s*\"([^\"]+)\"")
# Aliases that run a .NET command (DotNetCoreTest is the pre-Cake 2 name).
_ALIASES = {"DotNetTest": ("dotnet", "test"), "DotNetCoreTest": ("dotnet", "test")}
_CALL = re.compile(rf"\b({'|'.join(_ALIASES)})\s*\(")


def _tasks(text: str) -> dict[str, tuple[list[str], list[str]]]:
    """Each task, with its dependencies and the aliases it calls; a task's text runs to the next task."""
    starts = list(_TASK.finditer(text))
    ends = [found.start() for found in starts[1:]] + [len(text)]
    return {
        found[1]: (_DEPENDENCY.findall(text, found.end(), end), _CALL.findall(text, found.end(), end))
        for found, end in zip(starts, ends, strict=True)
    }


def _run_order(tasks: dict[str, tuple[list[str], list[str]]], target: str) -> list[str]:
    """The tasks `target` runs, each once, those it depends on first."""
    order: list[str] = []

    def visit(name: str, seen: frozenset[str]) -> None:
        if name in order or name in seen or name not in tasks:
            return
        for needed in tasks[name][0]:
            visit(needed, seen | {name})
        order.append(name)

    visit(target, frozenset())
    return order


def _cake(command: Command, context: Context) -> list[Expansion] | None:
    """The commands run by the tasks of the named (or default) target."""
    argv = resolved(command)
    if (prefix := starts_with(argv, *_CAKE)) is None:
        return None
    words, options = positional(("cake", *argv[len(prefix) :]), _OPTIONS)
    script = options.get("--script") or next((word for word in words if word.endswith(".cake")), _SCRIPT)
    path = joined(command.directory, script)
    if not context.project.exists(path):
        return [Unknown(origin=command.origin, subject="the Cake script", reason=f"{path} does not exist")]
    text = context.project.read_text(path)
    default = _DEFAULT_TARGET.search(text)
    target = options.get("--target") or options.get("-t") or (default[1] if default else "Default")
    tasks = _tasks(text)
    return [
        Invocation(
            argv=_ALIASES[alias], line=f"{alias} in the Cake task {task}", origin=Origin(path=path, at=(task, index))
        )
        for task in _run_order(tasks, target)
        for index, alias in enumerate(tasks[task][1])
    ]


CAKE_TARGETS = CommandExpander(name="Cake targets", expand=_cake)
