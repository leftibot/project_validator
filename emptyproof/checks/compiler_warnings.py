"""A strict warning set (compiler warnings or equivalent linters) is on for each compiler CI builds with; for the
shells, strict mode in every script (docs/rules.md section 2)."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.facts import Facts
from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_warnings
from emptyproof.policy.strict_mode import judge_strict_mode
from emptyproof.questions import LanguageAnswers
from emptyproof.questions.practices import warning_answers
from emptyproof.questions.strict_mode import STRICT_MODE_LANGUAGES, StrictModeAnswer, strict_mode_answers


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
