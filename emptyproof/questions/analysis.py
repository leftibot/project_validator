"""Static analysis and type checking questions: per language and unit, does CI run analyzers and type checkers?"""

from __future__ import annotations

from emptyproof.facts.analysis import ANALYSIS, CHECKS, TYPE_CHECK, Strictness
from emptyproof.questions import EVERY_KIND, Question
from emptyproof.questions.tooling import aspect_answers

static_analysis = aspect_answers(ANALYSIS, CHECKS)
type_checking = aspect_answers(TYPE_CHECK, Strictness.CHECKS)

STATIC_ANALYSIS_QUESTION = Question(
    name="static-analysis",
    description="Does CI run static analyzers on each language in each unit, and where are their checks defined?",
    answer=static_analysis,
    kinds=EVERY_KIND,
)
TYPE_CHECKING_QUESTION = Question(
    name="type-checking",
    description="Does CI type check each language in each unit, and does it do so strictly?",
    answer=type_checking,
)

__all__ = ["STATIC_ANALYSIS_QUESTION", "TYPE_CHECKING_QUESTION", "static_analysis", "type_checking"]
