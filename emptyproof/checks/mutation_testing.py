"""CI runs mutation testing, so the tests are shown to catch the faults they should."""

from __future__ import annotations

from emptyproof.facts.mutation import MUTATION
from emptyproof.judging import answered_check
from emptyproof.policy.mutation import judge_mutation
from emptyproof.questions.mutation import mutation as mutation_answers

mutation_testing = answered_check(
    name="mutation-testing",
    description=(
        "CI runs mutation testing (e.g. mutmut, cargo-mutants, StrykerJS, PIT), "
        "ideally on a pull request's changes only"
    ),
    aspect=MUTATION,
    answers=mutation_answers,
    judge=judge_mutation,
)
