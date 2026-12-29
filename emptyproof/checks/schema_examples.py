"""CI checks the examples of each format's schemas: valid ones pass and invalid ones fail (e.g. `ajv test`,
spectral, schemathesis)."""

from __future__ import annotations

from emptyproof.facts.schema import EXAMPLES
from emptyproof.judging import answered_check
from emptyproof.policy.schema import judge_schema_examples
from emptyproof.questions.schema import schema_examples as example_answers

schema_examples = answered_check(
    name="schema-examples",
    description="CI checks the examples that come with each format's schemas in each unit: valid ones that must "
    "pass and invalid ones that must fail (ajv test, a validator run on examples/, spectral, schemathesis)",
    aspect=EXAMPLES,
    answers=example_answers,
    judge=judge_schema_examples,
)
