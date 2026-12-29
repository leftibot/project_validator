"""CI builds compiled languages on each platform in Debug and Release, and runs each sanitizer in both."""

from __future__ import annotations

from dataclasses import replace

from emptyproof.facts.axes import handled
from emptyproof.judging import answered_check
from emptyproof.policy.platforms import judge_build_types
from emptyproof.questions.platforms import platform_answers

ci_build_types = replace(
    answered_check(
        name="ci-build-types",
        description="CI builds Debug and Release everywhere, and runs each sanitizer in both",
        languages=handled(compiled=True),
        answers=platform_answers,
        judge=judge_build_types,
    ),
)
