"""Scripts that can only end in failure: commands that only print (`echo …`), then `exit 1` or `false` (upstream
#783), as a step's whole script or the branch a test's failure takes (#808)."""

from __future__ import annotations

import re

from project_validator import policy_tables
from project_validator.facts.shell_syntax import Pipeline, Script, Simple

_TABLE = policy_tables.load("inert_commands")
_PRINTS = frozenset((name,) for name in _TABLE["programs_that_do_nothing"])
_ONLY_FAIL = frozenset((name,) for name in _TABLE["programs_that_only_fail"])
_NOT_ZERO = re.compile(r"[1-9]\d*")


def _alone(pipeline: Pipeline) -> tuple[str, ...] | None:
    """The words of a pipeline's one plain command; None if it is negated, piped or compound."""
    if pipeline.negated or len(pipeline.commands) != 1 or not isinstance(pipeline.commands[0], Simple):
        return None
    return tuple(word.value for word in pipeline.commands[0].words)


def fails(words: tuple[str, ...], *, after_failure: bool = False) -> bool:
    """Whether a command can only fail: a program that only fails (`false`), or `exit` with a status that is not 0.
    `after_failure` (`|| exit`), an `exit` or `return` other than `exit 0` too, which passes the failure on (#856)."""
    if words[:1] in _ONLY_FAIL:
        return True
    if after_failure:
        return words[:1] in (("exit",), ("return",)) and words[1:] != ("0",)
    return words[:1] == ("exit",) and len(words) == 2 and bool(_NOT_ZERO.fullmatch(words[1]))


def ends_in_failure(tree: Script) -> bool:
    """Whether a script can only end in failure: commands that only print, then one that only fails."""
    run = [_alone(pipeline) for item in tree.items for pipeline in item.list.pipelines]
    # After `||` the last command does not run: a print before it succeeds.
    if tree.errors or not run or None in run or "||" in tree.items[-1].list.operators:
        return False
    *before, last = (words for words in run if words is not None)
    return all(words[:1] in _PRINTS for words in before) and fails(last)


__all__ = ["ends_in_failure", "fails"]
