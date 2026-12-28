"""Policy: how answers (`project_validator.questions`) are judged, one module per practice.

Kept apart from the questions so it can become configurable without touching extraction. An unknown answer is a gap
in the validator (configuration it cannot read), not a finding about the project, so it is an error unless
`--allow-unknown` is given; then only what could be read is judged.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from project_validator.core import Detail, Result, Status, reworded
from project_validator.questions import Answer
from project_validator.questions.tooling import ToolAnswer

_ALLOW_UNKNOWN = "pass --allow-unknown to judge only what could be read"
# An unread reusable workflow or action may already run what is missing (upstream #487), so check it before adding.
_UNREAD_CI = re.compile(r"reusable workflow .* is not read|action\.yml is not read: ")
_CHECK_UNREAD = "check the reusable workflows and actions CI uses, which may already do this"
# Each unknown's detail starts so; the score makes each one a next step (upstream #586).
UNREAD = "not read: "
# Another repository's action or reusable workflow, which `--fetch` reads; anything else needs a readable step.
_FETCHED = re.compile(
    r"the action [\w.-]+/[\w.-]+\S*@\S+: its action\.yml is not read"
    r"|reusable workflow [\w.-]+/[\w.-]+/\S+@\S+, which is not read"
)
_FETCH = "pass --fetch to read it"
_READABLE = "run the tool in a step the validator reads (a plain `run:` command), or correct what the reason names"


class Judge[A](Protocol):
    """A policy: the judgement of one answer, erring on an unknown one unless `allow_unknown`."""

    def __call__(self, answer: A, /, *, allow_unknown: bool) -> Result: ...


def unknown(
    message: str, unknowns: Iterable[str], *details: str, because: str = "some of what it runs could not be read"
) -> Result:
    """The error for an unknown answer: what could not be read, what could, and what to do (checking unread
    reusable workflows and actions first, then the policy's advice)."""
    unread = tuple(dict.fromkeys(reworded(f"{UNREAD}{found}", found) for found in unknowns))
    check = (_CHECK_UNREAD,) if any(_UNREAD_CI.search(found) for found in unread) else ()
    return Result(
        status=Status.UNKNOWN,
        message=f"{message} is unknown: {because}",
        details=(*unread, *check, *details, _ALLOW_UNKNOWN),
    )


def lifted(result: Result, unknowns: Iterable[str], asks: str, *, allow_unknown: bool) -> Result:
    """A failure or warning that what was not read could make good (a job that adds the gate or its rest): unknown,
    keeping what was found as its floor, unless unknowns are allowed (docs/rules.md section 1, rule 2)."""
    if result.status not in (Status.FAIL, Status.WARN) or allow_unknown or not (unread := tuple(unknowns)):
        return result
    return replace(unknown(asks, unread, *result.details), floor=result.fill, share=result.share, notes=result.notes)


def unread_action(detail: str) -> str:
    """What makes an unread item's detail readable: `--fetch` for another repository's workflow or action, else a
    readable step."""
    return _FETCH if _FETCHED.search(detail) else _READABLE


def skipped_or_unknown(
    answer: Answer,
    unknowns: Iterable[str],
    *,
    impossible: str,
    asks: str,
    hint: str | None = None,
    allow_unknown: bool,
) -> Result | None:
    """Settle an answer before policy: skipped if impossible, an error if unknown and not allowed; else None.

    `impossible` is the skip reason, `asks` what is left open, `hint` how to meet it.
    """
    if answer is Answer.IMPOSSIBLE:
        return Result.skipped(impossible)
    if answer is Answer.UNKNOWN and not allow_unknown:
        return unknown(asks, unknowns, *(() if hint is None else (hint,)))
    return None


def either(items: Iterable[str]) -> str:
    """`a`, `a or b`, `a, b or c`."""
    items = list(items)
    return ", ".join(items[:-1]) + (" or " if len(items) > 1 else "") + (items[-1] if items else "")


def both(items: Iterable[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    items = list(items)
    return ", ".join(items[:-1]) + (" and " if len(items) > 1 else "") + (items[-1] if items else "")


def files(paths: Iterable[str], shown: int = 3) -> str:
    """`a, b, c`, or the first `shown` and how many more."""
    paths = list(paths)
    more = len(paths) - shown
    return ", ".join(paths) if more <= 0 else f"{', '.join(paths[:shown])} and {more} more"


def configured_idle(tool: str, paths: Iterable[str]) -> str:
    """`eslint is configured (.eslintrc.cjs) but does not run`, about that file when it names one."""
    paths = list(paths)
    return Detail.about(f"{tool} is configured ({files(paths)}) but does not run", paths)


def alternatives(ways: Iterable[str]) -> str:
    """`a`, or `a (or b, c)`: the first way, and the others."""
    ways = list(ways)
    return ways[0] + (f" (or {either(ways[1:])})" if len(ways) > 1 else "") if ways else ""


def named_tool(answer: ToolAnswer, tool: str) -> str:
    """A tool, with the files that define it."""
    defined = answer.definitions((tool,))
    return f"{tool} ({files(defined)})" if defined else tool


def tools_ran(answer: ToolAnswer) -> str:
    """`a runs`, `a and b run`: the tools CI runs, each with the files that define it."""
    running = [named_tool(answer, tool) for tool in answer.providing()]
    return f"{both(running)} {'runs' if len(running) == 1 else 'run'}"


__all__ = [
    "UNREAD",
    "Judge",
    "alternatives",
    "both",
    "either",
    "files",
    "lifted",
    "named_tool",
    "skipped_or_unknown",
    "tools_ran",
    "unknown",
    "unread_action",
]
