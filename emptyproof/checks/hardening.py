"""Binary hardening (stack protectors, control-flow protection, PIE, ...) is on for each compiler CI builds with.

Not code security scanning nor dependency auditing; a language that builds no binary asks for none.
"""

from __future__ import annotations

from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_hardening
from emptyproof.questions.practices import hardening_answers

hardening = answered_check(
    name=PracticeName.HARDENING,
    description="Security hardening options are enabled",
    languages=handled(PracticeName.HARDENING),
    answers=hardening_answers,
    judge=judge_hardening,
)
