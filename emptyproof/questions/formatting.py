"""Formatting question: per language and unit, does CI run a formatter check, and where is formatting defined?"""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.facts import Facts
from emptyproof.facts.formatting import FORMAT, Enforcement
from emptyproof.questions import EVERY_KIND, Question, runs_of
from emptyproof.questions.tooling import ToolAnswer, aspect_answers, extended, with_fields


@dataclass(frozen=True, slots=True, kw_only=True)
class FormatAnswer(ToolAnswer):
    """Whether CI enforces the language's formatting in the unit. `unlanded`: tools whose fixes do not land in the
    change, each with why (see `ToolRun.unlanded`, upstream #728)."""

    unlanded: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, object]:
        # Only where it is so, as the tool answer's other occasional fields are.
        return {**ToolAnswer.as_dict(self), **({"unlanded": dict(self.unlanded)} if self.unlanded else {})}


def format_answer(asked: ToolAnswer, facts: Facts) -> FormatAnswer:
    """`asked`, with the tools whose fixes land nowhere in every run that decides the answer: the enforcing runs, or
    every run where none enforces."""
    runs = runs_of(FORMAT, asked.language, asked.unit, facts, auxiliary=asked.auxiliary)
    deciding = [run for run in runs if asked.level in run.provides[FORMAT]] or runs
    reasons: dict[str, list[str]] = {}
    for run in deciding:
        reasons.setdefault(run.tool, []).append(run.unlanded)
    unlanded = tuple((tool, found[0]) for tool, found in reasons.items() if all(found))
    return with_fields(FormatAnswer, asked, unlanded=unlanded)


formatting = extended(aspect_answers(FORMAT, Enforcement.CHECK), format_answer)
FORMATTING_QUESTION = Question(
    name="formatting",
    description="Does CI enforce the formatting of each language in each unit, and where is the formatting defined?",
    answer=formatting,
    kinds=EVERY_KIND,
)

__all__ = ["FORMATTING_QUESTION", "FormatAnswer", "format_answer", "formatting"]
