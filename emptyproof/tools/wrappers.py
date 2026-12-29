"""Language-independent launchers that run the command after them (`sudo make`, `timeout 5m make check`, xargs)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

from emptyproof.facts import Command
from emptyproof.facts.expansion import Action, CommandExpander, Expansion, Launched, launcher
from emptyproof.facts.file_lists import source
from emptyproof.facts.shell import ShellCommand, split_script

if TYPE_CHECKING:
    from emptyproof.core import Context

WRAPPERS = launcher(
    "wrappers",
    (
        *((name,) for name in ("sudo", "time", "nice", "env", "nohup", "xvfb-run", "catchsegv", "exec")),
        *((name,) for name in ("emcmake", "emmake", "emconfigure", "scan-build", "ccache", "sccache")),
    ),
    with_values=frozenset({"-u", "--user", "-g", "--group", "-n", "--adjustment"}),
)
# Only the plain launcher's function: a module-level expander here would also be found and run.
_XARGS = launcher(
    "xargs",
    (("xargs",),),
    with_values=frozenset(
        {"-n", "-P", "-I", "-L", "-d", "-E", "-s", "-a", "--max-args", "--max-procs", "--delimiter", "--arg-file"}
    ),
).expand


def _xargs(command: Command, context: Context) -> list[Expansion] | None:
    expansions = _XARGS(command, context)
    if expansions is None:
        return None
    fed = source(command.piped)
    return [replace(found, fed=fed) if isinstance(found, Launched) else found for found in expansions]


# xargs appends the files the piped-in command lists.
XARGS = CommandExpander(name="xargs", expand=_xargs, anywhere=True)

_EXEC = frozenset({"-exec", "-execdir"})


def _find_exec(command: Command, _: Context) -> list[Expansion] | None:
    """The command after `find … -exec`, fed the files the find lists."""
    argv = command.argv
    if argv[:1] != ("find",) or not (_EXEC & set(argv)):
        return None
    at = next(index for index, word in enumerate(argv) if word in _EXEC)
    end = next((index for index in range(at + 1, len(argv)) if argv[index] in (";", "+")), len(argv))
    launched = tuple(word for word in argv[at + 1 : end] if word != "{}")
    return [Launched(argv=launched, fed=argv[:at])] if launched else []


FIND_EXEC = CommandExpander(name="find -exec", expand=_find_exec, anywhere=True)


def _builtin_command(command: Command, _: Context) -> list[Expansion] | None:
    """The program the shell's `command` builtin runs, past a function of its name; with an option (`command -v`) it
    looks the name up or runs nothing read here."""
    argv = command.argv
    if argv[:1] != ("command",) or len(argv) < 2 or argv[1].startswith("-"):
        return None
    return [Launched(argv=argv[1:])]


COMMAND = CommandExpander(name="command", expand=_builtin_command, anywhere=True)
# timeout runs its command after its options and a duration.
TIMEOUT = launcher(
    "timeout", (("timeout",),), with_values=frozenset({"-s", "--signal", "-k", "--kill-after"}), positionals=1
)


def _run_input(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """The commands of an action's `run` input."""
    return tuple(found.argv for found in split_script(inputs.get("run", "")) if isinstance(found, ShellCommand))


# coactions/setup-xvfb runs its `run` input under a virtual display.
XVFB_ACTION = Action(name="coactions/setup-xvfb", runs=_run_input)
# vmactions run their `run` input in the virtual machine they boot.
VM_ACTIONS = tuple(
    Action(name=f"vmactions/{system}-vm", runs=_run_input)
    for system in ("freebsd", "openbsd", "netbsd", "dragonflybsd", "solaris", "omnios")
)


def _command_input(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """The commands of an action's `command` input."""
    return tuple(found.argv for found in split_script(inputs.get("command", "")) if isinstance(found, ShellCommand))


# Retry actions run their `command` input until it succeeds, and fail the step when every attempt fails.
RETRY_ACTIONS = tuple(
    Action(name=name, runs=_command_input) for name in ("nick-fields/retry", "wandalen/wretry.action")
)
