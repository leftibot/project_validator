"""Dependency auditing as a tool aspect: a run checks dependencies against known vulnerabilities."""

from __future__ import annotations

from collections.abc import Iterable

from project_validator.facts import Setting
from project_validator.facts.tools import RUNS, Claim, Run, Tool, aspect_tool, provided

AUDIT = "audit"


def auditor(*, name: str, languages: frozenset[str], how: str, audits: Claim, reads: tuple[str, ...] = ()) -> Tool:
    """A dependency auditor of `languages`: `how` to run it."""
    return aspect_tool(AUDIT, RUNS, name=name, languages=languages, how=how, claims=audits, reads=reads)


def audited(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(AUDIT, RUNS, read=read, heuristic=heuristic)


__all__ = ["AUDIT", "RUNS", "audited", "auditor"]
