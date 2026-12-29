"""The one-level policy over the shared tool model: a tool run passes; none fails."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import Judge, either, skipped_or_unknown
from emptyproof.questions import Answer
from emptyproof.questions.tooling import ToolAnswer


def required(*, level: str, impossible: str, passed: str, asks: str, missing: str) -> Judge[ToolAnswer]:
    """A policy that passes when CI provides `level` and fails otherwise, with a hint to add a tool.

    Messages: `passed` (with `{tools}`), `missing`, `impossible` (with `{language}`), and `asks` for an unknown answer.
    """

    def judge(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
        hint = f"consider running in CI: {either(answer.how(level))}"
        settled = skipped_or_unknown(
            answer.answer,
            answer.unknowns,
            impossible=impossible.format(language=answer.language),
            asks=asks,
            hint=hint,
            allow_unknown=allow_unknown,
        )
        if settled is not None:
            return settled
        if answer.answer is Answer.YES:
            return Result.passed(passed.format(tools=", ".join(answer.providing())))
        return Result.failed(missing, hint)

    return judge


__all__ = ["required"]
