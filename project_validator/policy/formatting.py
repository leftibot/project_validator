"""Formatting policy: CI enforces formatting with a tool whose format is defined, by a file or by default."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.facts.formatting import Enforcement
from project_validator.policy import alternatives, either, skipped_or_unknown
from project_validator.policy import files as files_listed
from project_validator.questions import Answer
from project_validator.questions.formatting import FormatAnswer
from project_validator.questions.tooling import ToolAnswer


def _hint(answer: ToolAnswer) -> str:
    """The tools that check formatting, or else those that rewrite files (the job then fails on the diff)."""
    return f"consider a CI job that runs {alternatives(answer.how(Enforcement.CHECK) or answer.how(Enforcement.APPLY))}"


# How a commit step lands its fixes on a pull request (upstream #728).
_LAND_HINT = "to land them, check out the pull request's branch (actions/checkout with `ref: ${{ github.head_ref }}`)"


def _unlanded(answer: FormatAnswer) -> tuple[str, ...]:
    return tuple(f"{tool}'s fixes do not land in the change: {why}" for tool, why in answer.unlanded)


def _enforced(answer: FormatAnswer) -> Result:
    tools = ", ".join(answer.providing())
    if undefined := answer.undefined():
        return Result.failed(f"no {either(undefined)} configuration found; formatting is not defined", _hint(answer))
    # Enforced only by a commit step's failed push: it passes, and says so.
    notes = (*found, _LAND_HINT) if (found := _unlanded(answer)) else ()
    if files := answer.definitions(answer.providing()):
        return Result.passed(f"{files_listed(files)} is defined and CI runs {tools}", *notes)
    return Result.passed(f"CI enforces the {tools} style", *notes)


def judge_formatting(answer: FormatAnswer, *, allow_unknown: bool) -> Result:
    """Pass when CI enforces a defined format; defined but not enforced fails."""
    hint = _hint(answer)
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known tool formats {answer.language}",
        asks="whether CI enforces the formatting",
        hint=hint,
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if answer.answer is Answer.YES:
        return _enforced(answer)
    names = either(answer.names())
    if applied := answer.others():
        rewrites = f"CI runs {', '.join(applied)} but only to rewrite files; nothing fails when they are not formatted"
        return Result.failed(rewrites, *_unlanded(answer), hint)
    if files := answer.definitions():
        return Result.failed(f"{files_listed(files)} is defined but CI does not run {names}", hint)
    if all(tool.needs_definition for tool in answer.known):
        return Result.failed(f"no {names} configuration found; formatting is not defined", hint)
    return Result.failed(f"CI never runs {names}; its formatting is not enforced", hint)


__all__ = ["judge_formatting"]
