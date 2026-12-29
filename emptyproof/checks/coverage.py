from __future__ import annotations

from emptyproof.facts.coverage import COVERAGE
from emptyproof.judging import answered_check
from emptyproof.policy.coverage import judge_coverage
from emptyproof.questions.coverage import language_coverage

coverage = answered_check(
    name="coverage",
    description="CI measures branch coverage (or the finest the language's tools measure), reports it where it can be "
    "seen and fails under a threshold; path coverage is a bonus",
    aspect=COVERAGE,
    answers=language_coverage,
    judge=judge_coverage,
)
