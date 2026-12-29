"""The copy-paste question: does CI run a duplicate code detector over each language's code, per unit?"""

from __future__ import annotations

from emptyproof.facts.copy_paste import COPY_PASTE, DETECTED
from emptyproof.questions import Question
from emptyproof.questions.tooling import aspect_answers

copy_paste = aspect_answers(COPY_PASTE, DETECTED)
COPY_PASTE_QUESTION = Question(
    name="copy-paste-detection",
    description="Does CI run copy-paste detection over each language's code in each unit?",
    answer=copy_paste,
)

__all__ = ["COPY_PASTE_QUESTION", "copy_paste"]
