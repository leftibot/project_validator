"""Mutation testing policy: CI runs a mutation tester that fails on surviving mutants; running it on a pull request's
changes only is a bonus. A run that only reports survivors is nothing in effect (docs/rules.md section 1, #556)."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.facts.mutation import INCREMENTAL, REPORTS, RUNS, gate_table
from emptyproof.policy import either, skipped_or_unknown, tools_ran
from emptyproof.policy import files as files_listed
from emptyproof.questions import Answer
from emptyproof.questions.tooling import ToolAnswer

# Results kept between a pull request's runs are kept with its head commit: the merge commit CI checks out is
# replaced by each push, so a later run cannot tell what changed since it.
_KEEPING = (
    "; to keep the results between pushes, record the pull request's head commit with them, not the merge commit CI "
    "checks out, which each push replaces"
)


def _passed(answer: ToolAnswer) -> Result:
    ran = tools_ran(answer)
    if answer.providing(INCREMENTAL):
        return Result.passed(f"{ran}; on the pull request's changes only (bonus)")
    if ways := answer.how(INCREMENTAL):
        return Result.passed(ran, f"consider running it on the pull request's changes only: {either(ways)}{_KEEPING}")
    return Result.passed(ran)


def _recipes(answer: ToolAnswer) -> tuple[str, ...]:
    """How to make each run that only reports survivors fail on them (`policy/mutation.toml`)."""
    reporting = (tool for tool, why in answer.advised() if why.startswith(REPORTS))
    return tuple(dict.fromkeys(hint for tool in reporting if (hint := gate_table(tool).get("hint"))))


def judge_mutation(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass when CI runs a mutation tester that fails on survivors; one that only reports them, configured but not
    run, or none, fails."""
    hint = f"consider running {either(answer.how(RUNS))} in CI"
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known mutation testing tool handles {answer.language}",
        asks="whether CI runs mutation testing",
        hint=hint,
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if answer.answer is Answer.YES:
        return _passed(answer)
    if recipes := _recipes(answer):
        return Result.failed("no mutation testing run fails on surviving mutants", *recipes)
    if configured := [name for name, _ in answer.defined]:
        idle = (
            f"{tool} is configured ({files_listed(answer.definitions((tool,)))}) but does not run"
            for tool in configured
        )
        return Result.failed("; ".join(idle), hint)
    return Result.failed("no mutation testing runs", hint)


__all__ = ["judge_mutation"]
