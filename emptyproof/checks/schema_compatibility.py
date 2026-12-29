"""CI checks each format's schemas for breaking changes against the main branch or a registry (e.g. `buf breaking`):
a schema is a contract."""

from __future__ import annotations

from emptyproof.facts.schema import COMPATIBILITY
from emptyproof.judging import answered_check
from emptyproof.policy.schema import judge_schema_compatibility
from emptyproof.questions.schema import schema_compatibility as compatibility_answers

schema_compatibility = answered_check(
    name="schema-compatibility",
    description="CI checks each format's schemas in each unit for breaking changes against the main branch or a "
    "registry (buf breaking, oasdiff breaking, json-schema-diff)",
    aspect=COMPATIBILITY,
    answers=compatibility_answers,
    judge=judge_schema_compatibility,
)
