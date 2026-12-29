"""The function-limits question: does CI limit function length, per language and unit?"""

from __future__ import annotations

from emptyproof.facts.limits import FUNCTION_LENGTH, LIMITS
from emptyproof.questions import Question
from emptyproof.questions.tooling import aspect_answers

function_limits = aspect_answers(FUNCTION_LENGTH, LIMITS)
FUNCTION_LIMITS_QUESTION = Question(
    name="function-limits",
    description="Does CI limit the length of each language's functions in each unit?",
    answer=function_limits,
)

__all__ = ["FUNCTION_LIMITS_QUESTION", "function_limits"]
