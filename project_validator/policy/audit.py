"""Dependency audit policy: CI checks dependencies for known vulnerabilities, wherever some are declared."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.facts.audit import RUNS
from project_validator.policy.tooling import required
from project_validator.questions.audit import AuditAnswer

_audited = required(
    level=RUNS,
    impossible="no known tool audits the dependencies of {language}",
    passed="CI audits the dependencies with {tools}",
    asks="whether CI audits the dependencies",
    missing="no dependency vulnerability audit found in what CI runs",
)


def judge_audit(answer: AuditAnswer, *, allow_unknown: bool) -> Result:
    """Skip a unit that declares no dependencies; else pass when CI audits them, and fail when it does not."""
    if answer.none_declared:
        return Result.skipped("no dependencies are declared, so there are none to audit")
    return _audited(answer, allow_unknown=allow_unknown)


__all__ = ["judge_audit"]
