"""Whether a command's failure fails its script, or the script ignores its exit status (upstream #334).

Without errexit (`set -e`) a shell continues after a failure; even with it, failures in a condition, before `||` or
before `&&` are ignored, and a pipeline's status is its last command's unless pipefail is on. A command whose status
is ignored cannot fail CI: it is advisory (see `Command.advisory`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.facts.shell import ShellCommand
from project_validator.facts.shell_syntax import Pipeline, Simple, parse


@dataclass(frozen=True, slots=True, kw_only=True)
class Shell:
    """A shell's errexit (`-e`, stop on failure) and pipefail (any failing pipeline command fails it) options."""

    errexit: bool = False
    pipefail: bool = False


# `sh -c`: make recipe lines, package scripts.
POSIX = Shell()
# GitHub's default shell on Linux and macOS, `bash -e {0}`, and its `sh`, `sh -e {0}`.
ERREXIT = Shell(errexit=True)
# GitHub's `shell: bash`, `bash --noprofile --norc -eo pipefail {0}`, and GitLab Runner's bash, `set -eo pipefail`.
STRICT = Shell(errexit=True, pipefail=True)

_SHELLS = frozenset({"sh", "bash", "dash", "ksh", "zsh"})
_OPTIONS = {"e": "errexit"}


def shell_of(command_line: str) -> Shell | None:
    """The options a shell command line sets (`bash -eo pipefail {0}`); None if it is not a POSIX shell."""
    words = command_line.split()
    if not words or PurePosixPath(words[0]).name not in _SHELLS:
        return None
    return set_options(POSIX, words[1:])


def set_options(shell: Shell, words: Sequence[str]) -> Shell:
    """`shell` after `set`-style options `words` (`-eu`, `+e`, `-euo pipefail`); long options are skipped and a
    non-option ends them."""
    rest = iter(words)
    for word in rest:
        if word == "--" or len(word) < 2 or word[0] not in "-+":
            break
        if word.startswith("--"):
            continue
        on = word[0] == "-"
        for letter in word[1:]:
            name = next(rest, "") if letter == "o" else _OPTIONS.get(letter, "")
            if name in ("errexit", "pipefail"):
                shell = replace(shell, **{name: on})
    return shell


def masked(commands: Sequence[ShellCommand], shell: Shell, *, followed: bool = False) -> list[str]:
    """For each command, why its failure cannot fail the script, or "" when it can.

    `set` commands update `shell` as the script goes and are never reported. `followed`: more script comes after (a
    GitLab job's next line), so none of these commands ends it.
    """
    last = -1 if followed else max((index for index, command in enumerate(commands) if not command.nested), default=-1)
    reasons = []
    waits: list[tuple[ShellCommand, str]] = []
    for index, command in enumerate(commands):
        reasons.append("" if command.nested or command.argv[0] == "set" else _reason(commands, index, shell, last))
        if command.argv[0] == "wait" and not command.nested:
            waits.append((command, _reason(commands, index, shell, last, background=False)))
        shell = after((command,), shell)
    # A background command whose `$!` a `wait` with a read status names can fail it (ground-truth rule, 2026-12-07).
    for index in range(len(commands)):
        if reasons[index] == _BACKGROUND and _waited(commands[_end(commands, index, _JOINS)].recorded, waits):
            reasons[index] = ""
    # A substitution's commands precede their enclosing command and share its status (upstream #479), unless an
    # `||` inside the substitution masks their pipeline (`$(a | b || true)`).
    for index in reversed(range(len(commands) - 1)):
        if commands[index].nested:
            fallback = _nested_fallback(commands, index)
            reasons[index] = f"|| {fallback}" if fallback else reasons[index + 1]
    return reasons


def _nested_fallback(commands: Sequence[ShellCommand], index: int) -> str:
    """The `||` command that can succeed after the substitution pipeline `commands[index]` is in, else ""."""
    while commands[index].operator in _PIPES and index + 1 < len(commands) and commands[index + 1].nested:
        index += 1
    return commands[index].fallback


def after(commands: Sequence[ShellCommand], shell: Shell) -> Shell:
    """`shell` after the `set` commands in `commands`."""
    for command in commands:
        if command.argv[0] == "set" and not command.nested:
            shell = set_options(shell, command.argv[1:])
    return shell


_CONDITIONS = {
    "if": "an if condition",
    "elif": "an elif condition",
    "while": "a while condition",
    "until": "an until condition",
    "!": "negated by !",
}
# How the reason starts for a command run late: after merge, or only on the pull requests someone labels.
AFTER_MERGE = "it runs only after merge"
BY_HAND = "it runs only by hand"
ON_LABEL = "it runs only when a pull request is labelled"
_BEFORE_AND = "before && in the middle of the script"
# Reasons that mean the script tests the command's status (`if grep …; then exit 1; fi`, `! grep …`,
# `grep … && exit 1`): a check's failure can still fail CI through what tests it.
TESTED = frozenset({*_CONDITIONS.values(), _BEFORE_AND})
_PIPES = frozenset({"|", "|&"})
_JOINS = frozenset({"&&", "||", *_PIPES})


def _end(commands: Sequence[ShellCommand], index: int, joined: frozenset[str]) -> int:
    """The last command of the chain starting at `index`, following `joined` operators."""
    while commands[index].operator in joined and index + 1 < len(commands) and not commands[index + 1].nested:
        index += 1
    return index


_BACKGROUND = "run in the background"


def _waited(recorded: Sequence[str], waits: Sequence[tuple[ShellCommand, str]]) -> bool:
    """Whether a `wait` names one of the `recorded` variables (`wait "$pid"`) and its status is read: it can fail the
    script, is a condition (`if ! wait "$pid"`), is followed by `||`, or `$?` is read after it."""
    names = {f"${name}" for name in recorded} | {f"${{{name}}}" for name in recorded}
    return any(
        any(
            argument in names or argument.startswith(tuple(f"${{{name}[" for name in recorded))
            for argument in wait.argv[1:]
        )
        and (not reason or wait.condition or wait.operator == "||" or wait.checked)
        for wait, reason in waits
    )


def _reason(commands: Sequence[ShellCommand], index: int, shell: Shell, last: int, *, background: bool = True) -> str:
    command = commands[index]
    pipeline, listed = _end(commands, index, _PIPES), _end(commands, index, _JOINS)
    if command.condition:
        return _CONDITIONS[command.condition]
    if background and commands[listed].operator == "&":
        return _BACKGROUND
    if command.operator in _PIPES and not shell.pipefail and not commands[pipeline].checked:
        return f"piped into {commands[index + 1].argv[0]} without pipefail"
    if fallback := commands[pipeline].fallback:
        return f"|| {fallback}"
    # A branch's last command ends the script when its compound commands do (upstream #775); not when more follows.
    # `last` is -1 (more script follows) or an index; at 0, `listed` is `last` itself (nested commands come not here).
    ended = listed == last or (last >= 0 and commands[listed].ends)  # pragma: no mutate
    if ended or commands[listed].checked or commands[pipeline].operator == "||":
        return ""
    if not shell.errexit:
        return "followed by other commands without set -e"
    return _BEFORE_AND if commands[pipeline].operator == "&&" else ""


_TABLE = policy_tables.load("inert_commands")
_PRINTS = frozenset((name,) for name in _TABLE["programs_that_do_nothing"])
_ONLY_FAIL = frozenset((name,) for name in _TABLE["programs_that_only_fail"])
_NOT_ZERO = re.compile(r"[1-9]\d*")


def _alone(pipeline: Pipeline) -> tuple[str, ...] | None:
    """The words of a pipeline's one plain command; None if it is negated, piped or compound."""
    if pipeline.negated or len(pipeline.commands) != 1 or not isinstance(pipeline.commands[0], Simple):
        return None
    return tuple(word.value for word in pipeline.commands[0].words)


def _fails(words: tuple[str, ...]) -> bool:
    """Whether a command only fails: `false`, or `exit` with a status that is not 0."""
    return words in _ONLY_FAIL or (words[:1] == ("exit",) and len(words) == 2 and bool(_NOT_ZERO.fullmatch(words[1])))


def only_fails(script: str) -> bool:
    """Whether `script` can only end in failure: commands that only print (`echo …`), then `exit 1` or `false`
    (upstream #783)."""
    tree = parse(script)
    run = [_alone(pipeline) for item in tree.items for pipeline in item.list.pipelines]
    # After `||` the last command does not run: a print before it succeeds.
    if tree.errors or not run or None in run or "||" in tree.items[-1].list.operators:
        return False
    *before, last = (words for words in run if words is not None)
    return all(words[:1] in _PRINTS for words in before) and _fails(last)


__all__ = [
    "AFTER_MERGE",
    "ERREXIT",
    "ON_LABEL",
    "POSIX",
    "STRICT",
    "TESTED",
    "Shell",
    "after",
    "masked",
    "only_fails",
    "set_options",
    "shell_of",
]
