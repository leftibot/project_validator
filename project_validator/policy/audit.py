"""Dependency audit policy: CI checks dependencies for known vulnerabilities, wherever some are declared."""

from __future__ import annotations

import posixpath

from project_validator.core import Result, Status
from project_validator.facts.audit import RUNS
from project_validator.policy.tooling import required
from project_validator.questions.audit import AuditAnswer
from project_validator.words import together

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
    if answer.unread:
        return Result.skipped(
            f"dependencies are declared only with {together(answer.unread)}, which no known auditor reads"
        )
    result = _audited(answer, allow_unknown=allow_unknown)
    if not answer.unlocked:
        return result
    hints = tuple(
        f"commit {lock} (`{command}`): the auditors read it, not {posixpath.basename(path)}"
        for _, lock, command, path in answer.unlocked
    )
    if result.status is not Status.PASS:
        return result.with_details(*hints)
    managers = together(manager for manager, *_ in answer.unlocked)
    return Result.failed(f"no auditor CI runs reads what {managers} declares", *hints)


__all__ = ["judge_audit"]
