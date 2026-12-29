"""The link-check question: does CI fail on a broken link in each documentation site, per format and unit?"""

from __future__ import annotations

from emptyproof.facts.links import CHECKED, LINKS
from emptyproof.questions import EVERY_KIND, Question
from emptyproof.questions.tooling import aspect_answers

link_check = aspect_answers(LINKS, CHECKED)
LINK_CHECK_QUESTION = Question(
    name="link-check",
    description="Does CI check the links of each documentation site in each unit?",
    answer=link_check,
    kinds=EVERY_KIND,
)

__all__ = ["LINK_CHECK_QUESTION", "link_check"]
