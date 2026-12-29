"""The security-scanning question: does CI scan the code for security problems, per language and unit?"""

from __future__ import annotations

from emptyproof.facts.security import SCANS, SECURITY
from emptyproof.questions import EVERY_KIND, Question
from emptyproof.questions.tooling import aspect_answers

security_scanning = aspect_answers(SECURITY, SCANS)
SECURITY_SCANNING_QUESTION = Question(
    name="security-scanning",
    description="Does CI scan each language's code in each unit for security problems?",
    answer=security_scanning,
    kinds=EVERY_KIND,
)

__all__ = ["SECURITY_SCANNING_QUESTION", "security_scanning"]
