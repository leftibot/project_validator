"""Migration-safety policy: CI checks database migrations for changes unsafe on a live database (a dropped column).

None fails, as nothing in effect does for every check (docs/rules.md section 1, #931).
"""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import both, either, unknown
from emptyproof.questions import Answer
from emptyproof.questions.tooling import ToolAnswer


def judge_migration_safety(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass when CI runs a migration linter; fail when it does not; skip without migrations."""
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped(f"no known tool checks {answer.language} migrations")
    migrations = answer.definitions()
    if not migrations and answer.unknown_definitions and not allow_unknown:
        return unknown("whether there are migrations", answer.unknown_definitions)
    if not migrations:
        return Result.skipped("no migrations to judge")
    found = f"{len(migrations)} migration file{'s' * (len(migrations) != 1)}"
    if answer.answer is Answer.YES:
        return Result.passed(f"CI checks the {found} for unsafe changes with {both(answer.providing())}")
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown("whether CI checks the migrations for unsafe changes", answer.unknowns)
    return Result.failed(
        f"{found}, but no CI configuration checks them for unsafe changes",
        f"consider running {either(answer.how())}",  # asked at LINTED
    )


__all__ = ["judge_migration_safety"]
