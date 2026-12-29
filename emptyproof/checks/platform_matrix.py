"""CI runs on several operating systems with several compilers (or interpreter and toolchain versions)."""

from __future__ import annotations

from dataclasses import replace

from emptyproof.facts.axes import handled
from emptyproof.judging import answered_check
from emptyproof.policy.platforms import judge_matrix
from emptyproof.questions.platforms import platform_answers

platform_matrix = replace(
    answered_check(
        name="platform-matrix",
        description="CI runs on several operating systems with several compilers (or interpreter/toolchain versions)",
        languages=handled(),
        answers=platform_answers,
        judge=judge_matrix,
    ),
)
