"""Schema policies: CI validates documents against their schemas, checks the schemas' examples, and checks for
breaking changes.

No validation fails: an unused schema guards nothing. The other two only warn: a schema may do without examples, and
one whose consumers are all in the repository may change freely.
"""

from __future__ import annotations

from project_validator.facts.schema import BREAKING, CHECKED, VALIDATES
from project_validator.policy.tooling import required

judge_schema_validation = required(
    level=VALIDATES,
    impossible="no known tool validates {language} documents against their schemas",
    passed="CI validates the documents against their schemas with {tools}",
    asks="whether CI validates the documents against their schemas",
    missing="no schema validation found in what CI runs",
)

judge_schema_examples = required(
    level=CHECKED,
    impossible="no known tool checks the examples of {language} schemas",
    passed="CI checks the schemas' examples with {tools}",
    asks="whether CI checks the schemas' examples",
    missing="no check of the schemas' examples found in what CI runs",
)

judge_schema_compatibility = required(
    level=BREAKING,
    impossible="no known tool checks {language} schemas for breaking changes",
    passed="CI checks the schemas for breaking changes with {tools}",
    asks="whether CI checks the schemas for breaking changes",
    missing="no check for breaking schema changes found in what CI runs",
)

__all__ = ["judge_schema_compatibility", "judge_schema_examples", "judge_schema_validation"]
