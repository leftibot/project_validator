"""The migration-safety question: per language and unit, does CI check database migrations for changes unsafe on a
live database?"""

from __future__ import annotations

from emptyproof.facts.migrations import LINTED, MIGRATIONS
from emptyproof.questions import Question
from emptyproof.questions.tooling import aspect_answers

migration_safety = aspect_answers(MIGRATIONS, LINTED)
MIGRATION_SAFETY_QUESTION = Question(
    name="migration-safety",
    description="Are there database migrations for each language in each unit, and does CI check them for unsafe "
    "changes?",
    answer=migration_safety,
)

__all__ = ["MIGRATION_SAFETY_QUESTION", "migration_safety"]
