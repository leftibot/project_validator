"""CI scans the code for security problems, with a multi-language scanner (e.g. CodeQL) or each language's lints."""

from __future__ import annotations

from emptyproof.facts.security import SECURITY
from emptyproof.judging import answered_check
from emptyproof.policy.security import judge_security
from emptyproof.questions.security import security_scanning as security_answers

security_scanning = answered_check(
    name="security-scanning",
    description="CI scans the code for security problems (CodeQL, GitLab SAST, or each language's security lints)",
    aspect=SECURITY,
    answers=security_answers,
    judge=judge_security,
)
