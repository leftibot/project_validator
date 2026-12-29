"""CI checks database migrations for changes unsafe on a live database (e.g. squawk, `atlas migrate lint`). A
project without migrations is not judged."""

from __future__ import annotations

from emptyproof.facts.migrations import MIGRATIONS
from emptyproof.judging import answered_check
from emptyproof.policy.migrations import judge_migration_safety
from emptyproof.questions.migrations import migration_safety as migration_answers

migration_safety = answered_check(
    name="migration-safety",
    description="CI checks each language's database migrations in each unit for changes that are unsafe to apply to "
    "a live database (squawk, atlas migrate lint, liquibase checks run). Fails otherwise; a project without migrations "
    "is not judged",
    aspect=MIGRATIONS,
    answers=migration_answers,
    judge=judge_migration_safety,
)
