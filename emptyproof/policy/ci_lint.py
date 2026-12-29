"""CI lint policy: each CI provider with a known configuration linter has it run."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import unknown
from emptyproof.questions import Answer
from emptyproof.questions.ci_lint import CiLintAnswer


def judge_ci_lint(answer: CiLintAnswer, *, allow_unknown: bool) -> Result:
    """Pass when every lintable provider is linted; fail with a hint for one that is not; skip when none is lintable."""
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        hints = [found.hint for found in answer.lintable() if not found.linters]
        return unknown("whether CI lints its configuration", answer.unknowns, *hints)
    if answer.answer is Answer.IMPOSSIBLE:
        if not answer.providers:
            return Result.skipped("no CI configuration")
        names = ", ".join(found.provider for found in answer.providers)
        return Result.skipped(f"no configuration linter is known for {names}")
    if missing := [found for found in answer.lintable() if not found.linters]:
        names = ", ".join(found.provider for found in missing)
        return Result.failed(f"CI does not lint its {names} configuration", *(found.hint for found in missing))
    listed = "; ".join(f"{found.provider}: {', '.join(found.linters)}" for found in answer.lintable())
    return Result.passed(f"CI lints its configuration ({listed})")


__all__ = ["judge_ci_lint"]
