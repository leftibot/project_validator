"""Schema-declared question: per format and unit, which schemas declare their dialect and identifier, and which not.

Superseded dialects and test-suite schemas are reported separately. Formats without self-declaring schemas
(YAML) are impossible.
"""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.core import Detail
from emptyproof.facts import Facts
from emptyproof.facts.declaration import SchemaDeclaration, declared_formats
from emptyproof.facts.structure import Unit
from emptyproof.facts.tools import owner
from emptyproof.questions import FORMATS, Answer, LanguageAnswers, Question, answer_dict, per_unit


@dataclass(frozen=True, slots=True, kw_only=True)
class DeclarationAnswer:
    """Whether the schemas of one format in one unit declare themselves.

    `what` is what each must declare; `declared` the schemas that do; `problems` what each leaves out
    (`path: no $id`); `outdated` those on a superseded dialect; `test_problems` those of test-suite schemas, which may
    be undeclared on purpose. `possible` is false when the format's schemas declare nothing.
    """

    language: str
    unit: str = "."
    what: str = ""
    declared: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    outdated: tuple[str, ...] = ()
    test_problems: tuple[str, ...] = ()
    possible: bool = True

    @property
    def answer(self) -> Answer:
        if not self.possible:
            return Answer.IMPOSSIBLE
        return Answer.NO if self.problems else Answer.YES

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            what=self.what,
            declared=list(self.declared),
            problems=list(self.problems),
            outdated=list(self.outdated),
            test_problems=list(self.test_problems),
        )


def _schemas(facts: Facts, format_: str, unit: str) -> list[SchemaDeclaration]:
    units = [found.directory for found in facts.of(Unit)] or ["."]
    return [
        schema
        for schema in facts.of(SchemaDeclaration)
        if schema.format == format_ and owner(schema.path, units) == unit
    ]


def _problems(schemas: list[SchemaDeclaration]) -> tuple[str, ...]:
    return tuple(Detail(f"{schema.path}: no {name}", file=schema.path) for schema in schemas for name in schema.missing)


def declaration_answer(format_: str, facts: Facts, unit: str = ".") -> DeclarationAnswer:
    """How the schemas of `format_` in `unit` declare themselves."""
    if format_ not in declared_formats():
        return DeclarationAnswer(language=format_, unit=unit, possible=False)
    schemas = _schemas(facts, format_, unit)
    judged = [schema for schema in schemas if schema.role != "test"]
    return DeclarationAnswer(
        language=format_,
        unit=unit,
        what=" or ".join(dict.fromkeys(schema.what for schema in schemas)),
        declared=tuple(schema.path for schema in judged if not schema.missing),
        problems=_problems(judged),
        outdated=tuple(
            Detail(f"{schema.path}: {schema.outdated}", file=schema.path) for schema in judged if schema.outdated
        ),
        test_problems=_problems([schema for schema in schemas if schema.role == "test"]),
    )


def schema_declarations(language: str, facts: Facts) -> LanguageAnswers[DeclarationAnswer]:
    return per_unit(language, facts, lambda unit, _: declaration_answer(language, facts, unit))


SCHEMA_DECLARED_QUESTION = Question(
    name="schema-declared",
    description="Which schemas of each format in each unit declare their dialect and identifier, and which do not?",
    answer=schema_declarations,
    kinds=FORMATS,
)

__all__ = ["SCHEMA_DECLARED_QUESTION", "DeclarationAnswer", "declaration_answer", "schema_declarations"]
