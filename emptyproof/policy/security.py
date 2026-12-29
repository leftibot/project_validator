"""Code security scanning policy: CI runs a multi-language scanner or the language's security lints; none fails."""

from __future__ import annotations

from emptyproof.facts.security import SCANS
from emptyproof.policy.tooling import required

judge_security = required(
    level=SCANS,
    impossible="no known tool scans {language} for security problems",
    passed="CI scans the code for security problems with {tools}",
    asks="whether CI scans the code for security problems",
    missing="no code security scanning found in what CI runs",
)

__all__ = ["judge_security"]
