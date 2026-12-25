"""Code security scanning as a tool aspect: a multi-language scanner (CodeQL) or a language's security lints
(bandit)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from project_validator.facts import Setting
from project_validator.facts.tools import Claim, Run, Tool, aspect_tool, provided

SECURITY = "security"
SCANS = "scans"


def scanner(*, name: str, languages: frozenset[str], how: str, scans: Claim, reads: tuple[str, ...] = ()) -> Tool:
    """A security scanner or lint for `languages`: `how` to run it."""
    return aspect_tool(SECURITY, SCANS, name=name, languages=languages, how=how, claims=scans, reads=reads)


def scanned(*, read: Iterable[Setting | str] = (), heuristic: bool = False, advisory: str = "") -> Run:
    """A scanner's run; an `advisory` one never fails (see `Run.advisory`)."""
    return replace(provided(SECURITY, SCANS, read=read, heuristic=heuristic), advisory=advisory)


__all__ = ["SCANS", "SECURITY", "scanned", "scanner"]
