"""The mutation-testing question: does CI run mutation testing, per language and unit (bonus: on a pull request's
changes only)?"""

from __future__ import annotations

from emptyproof.facts.mutation import MUTATION, RUNS
from emptyproof.questions import Question
from emptyproof.questions.tooling import aspect_answers

mutation = aspect_answers(MUTATION, RUNS)

MUTATION_QUESTION = Question(
    name="mutation-testing",
    description="Does CI run mutation testing on each language in each unit, and only on a pull request's changes?",
    answer=mutation,
)

__all__ = ["MUTATION_QUESTION", "mutation"]
