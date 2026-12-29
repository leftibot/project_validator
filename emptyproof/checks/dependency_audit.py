from __future__ import annotations

from emptyproof.facts.audit import AUDIT
from emptyproof.judging import answered_check
from emptyproof.policy.audit import judge_audit
from emptyproof.questions.audit import dependency_audit as audit_answers

dependency_audit = answered_check(
    name="dependency-audit",
    description="CI checks the dependencies against known vulnerabilities (e.g. pip-audit, cargo audit, govulncheck)",
    aspect=AUDIT,
    answers=audit_answers,
    judge=judge_audit,
)
