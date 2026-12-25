"""Migration linting as a tool aspect: a run fails on database migrations unsafe for a live database (e.g. squawk).

A linter's definitions are the migrations: Flyway-named files and `.sql` files under a migrations directory.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from project_validator.facts import Facts, Setting
from project_validator.facts.tools import Claim, Definition, Run, Tool, aspect_tool, provided

MIGRATIONS = "migrations"
LINTED = "linted"

# Flyway's versioned, undo and repeatable migrations: V1__init.sql, V2_1__add_index.sql, R__view.sql.
FLYWAY_MIGRATION = re.compile(r"(?:^|/)(?:[VU]\d[\w.]*|R)__[^/]*\.sql$")
MIGRATIONS_DIRECTORY = re.compile(r"(?:^|/)(?:migrations|db/migrate|db/migrations)/[^/]+\.sql$")
DESCRIBED = "migrations (V1__init.sql, or .sql files under migrations/, db/migrate/ or db/migrations/)"


def is_migration(path: str) -> bool:
    """Whether a path is a database migration, by name or directory."""
    return FLYWAY_MIGRATION.search(path) is not None or MIGRATIONS_DIRECTORY.search(path) is not None


def migration_files(facts: Facts) -> Iterator[str]:
    """The paths of the project's SQL migrations."""
    from project_validator.facts.structure import SourceFile  # structure reads the profiles, which define linters

    return (source.path for source in facts.of(SourceFile) if source.language == "SQL" and is_migration(source.path))


MIGRATION_DEFINITION = Definition(found=migration_files, default=False, describe=DESCRIBED)


def migration_linter(
    *, name: str, languages: frozenset[str], how: str, checks: Claim, reads: tuple[str, ...] = ()
) -> Tool:
    """A linter of `languages` migrations for unsafe changes: `how` to run it. Not asked without migrations."""
    return aspect_tool(
        MIGRATIONS,
        LINTED,
        name=name,
        languages=languages,
        how=how,
        claims=checks,
        reads=reads,
        definition=MIGRATION_DEFINITION,
    )


def migrations_linted(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(MIGRATIONS, LINTED, read=read, heuristic=heuristic)


__all__ = [
    "DESCRIBED",
    "FLYWAY_MIGRATION",
    "LINTED",
    "MIGRATIONS",
    "MIGRATIONS_DIRECTORY",
    "is_migration",
    "migration_files",
    "migration_linter",
    "migrations_linted",
]
