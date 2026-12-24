"""A strict warning set (compiler warnings or equivalent linters) is on for each compiler CI builds with; for the
shells, strict mode in every script (docs/rules.md section 2)."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.facts import Facts
from project_validator.facts.practices import PracticeName, handled
from project_validator.judging import answered_check
from project_validator.policy.practices import judge_warnings
from project_validator.policy.strict_mode import judge_strict_mode
from project_validator.questions import LanguageAnswers
from project_validator.questions.practices import warning_answers
from project_validator.questions.strict_mode import STRICT_MODE_LANGUAGES, StrictModeAnswer, strict_mode_answers


# Answers of two kinds (practice or strict mode): no one type argument fits both.
def _answers(language: str, facts: Facts) -> LanguageAnswers:  # type: ignore[type-arg]
    return (
        strict_mode_answers(language, facts) if language in STRICT_MODE_LANGUAGES else warning_answers(language, facts)
    )


def _judge(answer: object, *, allow_unknown: bool) -> Result:
    if isinstance(answer, StrictModeAnswer):
        return judge_strict_mode(answer, allow_unknown=allow_unknown)
    # Not a StrictModeAnswer, so a PracticeAnswer: the only other kind _answers gives.
    return judge_warnings(answer, allow_unknown=allow_unknown)  # type: ignore[arg-type]


compiler_warnings = answered_check(
    name=PracticeName.WARNINGS,
    description="A strict compiler warning (or lint) set is enabled; for the shells, strict mode",
    languages=lambda: handled(PracticeName.WARNINGS)() | STRICT_MODE_LANGUAGES,
    answers=_answers,
    judge=_judge,
)
