"""Static analyzers are configured and run, so they find bugs before review."""

from __future__ import annotations

from emptyproof.facts.analysis import ANALYSIS
from emptyproof.judging import answered_check
from emptyproof.policy.analysis import judge_analysis
from emptyproof.questions.analysis import static_analysis as analysis_answers

static_analysis = answered_check(
    name="static-analysis",
    description="Static analyzers are configured and run (e.g. clang-tidy and cppcheck, ruff check, clippy)",
    aspect=ANALYSIS,
    answers=analysis_answers,
    judge=judge_analysis,
)
