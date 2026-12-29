"""Tests and developer-only settings are guarded by PROJECT_IS_TOP_LEVEL (Meson: meson.is_subproject()), so the
project works as a subproject."""

from __future__ import annotations

from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_any_one
from emptyproof.questions.practices import top_level_guard_answers

top_level_guard = answered_check(
    name=PracticeName.TOP_LEVEL_GUARD,
    description="Tests and developer-only settings are guarded by PROJECT_IS_TOP_LEVEL (Meson: "
    "meson.is_subproject()), so the project works as a subproject",
    languages=handled(PracticeName.TOP_LEVEL_GUARD),
    answers=top_level_guard_answers,
    judge=judge_any_one,
)
