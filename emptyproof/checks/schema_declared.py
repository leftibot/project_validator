"""Every schema declares its dialect (e.g. `$schema`) and identifier (e.g. `$id`), so it is read as meant and can
be referred to. Judged per format, in each unit holding its files."""

from __future__ import annotations

from emptyproof.facts.declaration import declared_formats
from emptyproof.judging import answered_check
from emptyproof.policy.declaration import judge_schema_declared
from emptyproof.questions.declaration import schema_declarations

schema_declared = answered_check(
    name="schema-declared",
    description="Every schema declares its dialect and its identifier ($schema and $id, an openapi version and "
    "info.version, a targetNamespace, a syntax and package); a superseded dialect warns",
    languages=declared_formats,
    answers=schema_declarations,
    judge=judge_schema_declared,
)
