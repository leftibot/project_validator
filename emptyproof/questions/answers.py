"""Every question's answers about one project, as JSON-ready data (`--answers`)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from emptyproof.questions import Answer, Answered, LanguageAnswers, known_questions

if TYPE_CHECKING:
    from emptyproof.core import Context
    from emptyproof.ecosystems import Kind


def _listed(found: Answered, kind: Kind) -> bool:
    """Always list a language's answer; list a format's only where a tool could answer it, to avoid noise like YAML."""
    if kind == "language" or not isinstance(found, LanguageAnswers):
        return True
    units: tuple[Any, ...] = found.units
    return any(unit.answer is not Answer.IMPOSSIBLE for unit in units)


def answers(context: Context) -> dict[str, object]:
    """Each question's answers for the project's languages and formats it is about."""
    structure = context.structure
    names = {"language": sorted(structure.languages), "format": sorted(structure.formats)}
    return {
        question.name: [
            found.as_dict()
            for kind in ("language", "format")
            if kind in question.kinds
            for name in names[kind]
            if _listed(found := question.answer(name, context.facts), kind)
        ]
        for question in known_questions()
    }


__all__ = ["answers"]
