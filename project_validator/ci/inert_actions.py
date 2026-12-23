"""GitHub Actions known to run none of the project's code (upstream #273), listed in
`project_validator/policy/inert_actions.toml` (upstream #440).

An unread remote action may run any tool, so its job's work is unknown. A job using only listed actions is known to
run nothing the checks look for."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.facts.shell import ShellSyntaxError, split_words


@dataclass(frozen=True, slots=True)
class InertGroup:
    """Actions that run none of the project's code, and what they do instead."""

    does: str
    actions: tuple[str, ...]


_TABLE = policy_tables.load("inert_actions")
INERT_ACTIONS = tuple(InertGroup(group["does"], tuple(group["actions"])) for group in _TABLE["groups"])


@dataclass(frozen=True, slots=True)
class ScriptCall:
    """A call in a step's script that starts a program with literal words; `checked` when the program's failure
    fails the step."""

    argv: tuple[str, ...]
    line: str
    checked: bool


@dataclass(frozen=True, slots=True)
class _Programs:
    starts: re.Pattern[str]
    calls: tuple[str, ...]
    throws: frozenset[str]


_PROGRAMS = {
    action: _Programs(re.compile(entry["starts"]), tuple(entry["calls"]), frozenset(entry["throws"]))
    for action, entry in _TABLE["programs"].items()
}


def inert(repository: str) -> bool:
    """Whether the action `repository` (`owner/repo[/path]`, no `@ref`) is listed (or under a listed path)."""
    name = repository.lower()
    return any(name == listed or name.startswith(f"{listed}/") for group in INERT_ACTIONS for listed in group.actions)


def starts_programs(repository: str, inputs: Mapping[str, str]) -> bool:
    """Whether a listed action that runs the script its step gives (`actions/github-script`) is given one that starts
    programs not all read, so what it runs is unknown."""
    return script_calls(repository, inputs) is None


def script_calls(repository: str, inputs: Mapping[str, str]) -> tuple[ScriptCall, ...] | None:
    """The programs a listed action's script starts with literal words, in order; None when it may start others."""
    programs = _PROGRAMS.get(repository.lower())
    if programs is None:
        return ()
    found: list[ScriptCall] = []
    for value in inputs.values():
        if not programs.starts.search(value):
            continue
        calls = _calls(value, programs)
        if calls is None:
            return None
        found += calls
    return tuple(found)


_SHELL = re.compile(r"[|&;<>$`()*?\[\]{}~]")


def _calls(script: str, programs: _Programs) -> list[ScriptCall] | None:
    names = "|".join(re.escape(name) for name in sorted(programs.calls, key=len, reverse=True))
    callee = rf"(?<![\w$.])(?P<name>{names})|\.(?P<method>{names})"
    if "child_process" in script:  # its `exec`, bare or through an alias
        callee += r"|(?<![\w$])(?P<bare>exec)|\.(?P<aliased>exec)"
    found: list[ScriptCall] = []
    for match in re.finditer(rf"(?:{callee})\s*\(", script):
        name = next(group for group in match.groups() if group)
        words = _literal_words(script, match.end())
        if words is None:
            return None
        argv, options = words
        plain = not options or (options.startswith("{") and "ignoreReturnCode" not in options)
        checked = name in programs.throws and plain
        found.append(ScriptCall(argv, " ".join(argv), checked))
    return found or None


def _literal_words(script: str, at: int) -> tuple[tuple[str, ...], str] | None:
    """The program and arguments of a call whose arguments start at `at` (a literal command line, or a literal
    program and literal array), and its options text; None when any word is computed."""
    first, at = _string(script, _skip(script, at))
    if first is None:
        return None
    at = _skip(script, at)
    after = _skip(script, at + 1)
    argv: tuple[str, ...] | None
    if listed := script.startswith(",", at) and script.startswith("[", after):
        if (array := _literal_array(script, _skip(script, after + 1))) is None:
            return None
        rest, at = array
        argv = (first, *rest)
    elif (argv := _command_line(first)) is None:
        return None
    after = _skip(script, at + 1)
    if not argv or not script.startswith((",", ")"), at):
        return None
    if script.startswith(")", at):
        return argv, ""
    if not listed and not script.startswith("{", after):
        return None  # a computed second argument may be the arguments
    return argv, _object(script, after)


# A string literal, or a brace: what an object literal's extent rests on.
_OBJECT_TOKENS = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|[{}]""")


def _object(script: str, at: int) -> str:
    """The text of the object literal opening at `at`, to its closing brace: nested calls, objects and strings inside
    it do not end it (#835); to the end of the script when it never closes."""
    depth = 0
    for token in _OBJECT_TOKENS.finditer(script, at):
        depth += {"{": 1, "}": -1}.get(token[0], 0)  # pragma: no mutate (`-=` counts the same braces to 0)
        if depth == 0:
            return script[at : token.end()]  # pragma: no mutate (`start()` leaves out only the closing brace)
    return script[at:]


def _literal_array(script: str, at: int) -> tuple[list[str], int] | None:
    """The literal strings of an array whose first item is at `at`, and where its next argument starts; None when
    any is computed."""
    rest: list[str] = []
    while not script.startswith("]", at):
        word, at = _string(script, at)
        if word is None:
            return None
        rest.append(word)
        at = _skip(script, at)
        at = _skip(script, at + 1) if script.startswith(",", at) else at
        if not script.startswith(("]", "'", '"', "`"), at):
            return None
    return rest, _skip(script, at + 1)


def _command_line(text: str) -> tuple[str, ...] | None:
    """The words of a literal command line; None when a shell runs it or it does not split."""
    if _SHELL.search(text):
        return None  # a shell runs it: its words are not plain
    try:
        return split_words(text)
    except ShellSyntaxError:
        return None


def _skip(script: str, at: int) -> int:
    while at < len(script) and script[at].isspace():
        at += 1
    return at


def _string(script: str, at: int) -> tuple[str | None, int]:
    """The string literal at `at` and the index after it; None when there is none or it interpolates."""
    quote = script[at : at + 1]
    if quote not in ("'", '"', "`"):
        return None, at
    text: list[str] = []
    at += 1
    while at < len(script) and script[at] != quote:
        if script[at] == "\\":
            at += 1
        elif quote == "`" and script.startswith("${", at):
            return None, at
        text.append(script[at : at + 1])
        at += 1
    return "".join(text), at + 1


__all__ = ["INERT_ACTIONS", "InertGroup", "ScriptCall", "inert", "script_calls", "starts_programs"]
