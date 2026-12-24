"""CI validates each format's documents against their schemas (e.g. check-jsonschema, kubeconform), and data files
with a published schema (docs/rules.md section 1)."""

from __future__ import annotations

from dataclasses import replace

from project_validator.core import Check, Context, Result, Status
from project_validator.facts.schema import SCHEMA
from project_validator.judging import answered_check
from project_validator.policy.published_schemas import published
from project_validator.policy.schema import judge_schema_validation
from project_validator.questions.schema import schema_validation as schema_answers


def own_check() -> Check:
    """The formats' own part: documents validated against their schemas, per unit."""
    return answered_check(
        name="schema-validation",
        description="CI validates each format's documents in each unit against their schemas (check-jsonschema, "
        "ajv, kubeconform, helm lint --strict), and data files with a published schema",
        aspect=SCHEMA,
        answers=schema_answers,
        judge=judge_schema_validation,
    )


# Held in a mapping so that discovery finds one check here: `schema_validation`.
_INNER: dict[str, Check] = {"check": own_check()}


def _run(context: Context) -> Result:
    own = _INNER["check"].run(context)
    found = published(context)
    if found is None:
        return own
    # A skipped result names no places today; one that did would still be no place judged.
    places = (*(own.places if own.status is not Status.SKIP else ()), found)  # pragma: no mutate
    worst = max((place.result for place in places), key=lambda result: result.status.severity)
    if own.status is Status.SKIP:
        return replace(found.result, places=places)
    message = f"{own.message}; Published schemas: {found.result.message}"
    return replace(own, status=worst.status, message=message, places=places)


# Every project: a file with a published schema (dependabot.yml) may be in any of them.
schema_validation = replace(_INNER["check"], run=_run, languages_from=frozenset)
