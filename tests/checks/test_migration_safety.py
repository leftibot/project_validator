"""The migration-safety check: CI checks database migrations for unsafe changes, or it warns.

A project without migrations is not judged."""

from __future__ import annotations

import unittest

from project_validator.checks.migration_safety import migration_safety
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Result, Status
from project_validator.facts.migrations import LINTED, MIGRATIONS, is_migration
from project_validator.policy import unknown
from project_validator.policy.migrations import judge_migration_safety
from project_validator.questions import Answer
from project_validator.questions.tooling import KnownTool, ToolAnswer
from project_validator.runner import run_check
from tests.support import ci, github_action, make_context, run_in_layout, temp_project

CHECKED = "CI checks the 1 migration file for unsafe changes with {}"
# Nothing in effect fails, as for every check (docs/rules.md section 1, #931).
NOT_CHECKED = (Status.FAIL, "1 migration file, but no CI configuration checks them for unsafe changes")
LAYOUT = "SQL migrations"


class MigrationSafetyTests(unittest.TestCase):
    def test_applies_to_sql(self) -> None:
        self.assertEqual(migration_safety.aspect, MIGRATIONS)
        self.assertEqual(migration_safety.languages, frozenset({"SQL"}))

    def test_migrations_are_told_by_their_name_or_directory(self) -> None:
        for path in (
            "migrations/V1__init.sql",
            "db/migrate/20240101_orders.sql",
            "db/migrations/001_orders.sql",
            "sql/V2_1__add_index.sql",
            "sql/R__orders_view.sql",
            "sql/U2__drop_index.sql",
        ):
            with self.subTest(path=path):
                self.assertTrue(is_migration(path))
        for path in ("schema.sql", "models/orders.sql", "migrations/README.md", "tests/orders.sql"):
            with self.subTest(path=path):
                self.assertFalse(is_migration(path))

    def test_a_migration_linter_run_passes_and_none_warns(self) -> None:
        for line, tool in (
            ("squawk migrations/*.sql", "squawk"),
            ("npx --yes squawk-cli migrations/*.sql", "squawk"),
            ("atlas migrate lint --dir file://migrations --dev-url docker://postgres/16/dev", "atlas migrate lint"),
            ("liquibase checks run --changelog-file changelog.xml", "liquibase checks"),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    run_in_layout(self, LAYOUT, migration_safety, ci(line)), Result.passed(CHECKED.format(tool))
                )
        for line in (
            "flyway migrate",
            "atlas migrate apply --dir file://migrations",
            "liquibase update",
            "sqlfluff lint .",
        ):
            with self.subTest(line=line):
                result = run_in_layout(self, LAYOUT, migration_safety, ci(line))
                self.assertEqual((result.status, result.message), NOT_CHECKED)
                self.assertIn("squawk migrations/*.sql", result.details[0])

    def test_squawk_is_an_analysis_of_the_sql_too(self) -> None:
        self.assertEqual(
            run_in_layout(self, LAYOUT, static_analysis, ci("squawk migrations/*.sql")).status, Status.PASS
        )

    def test_the_actions(self) -> None:
        failing = github_action("sbdchd/squawk-action@v1", pattern="migrations/*.sql", **{"fail-on-violations": "true"})
        self.assertEqual(
            run_in_layout(self, LAYOUT, migration_safety, failing), Result.passed(CHECKED.format("squawk"))
        )
        # By default the action comments on the pull request and fails nothing: nothing in effect fails (#931).
        commenting = github_action("sbdchd/squawk-action@v1", pattern="migrations/*.sql")
        self.assertEqual(run_in_layout(self, LAYOUT, migration_safety, commenting).status, Status.FAIL)
        atlas = github_action(
            "ariga/atlas-action/migrate/lint@v1", dir="file://migrations", **{"dev-url": "sqlite://dev"}
        )
        self.assertEqual(
            run_in_layout(self, LAYOUT, migration_safety, atlas), Result.passed(CHECKED.format("atlas migrate lint"))
        )

    def test_a_project_without_migrations_is_not_judged(self) -> None:
        # dbt has models, not migrations: nothing to check.
        for files in (ci("dbt build"), ci("dbt build", "squawk models/*.sql")):
            with self.subTest(files=files):
                result = run_in_layout(self, "dbt project", migration_safety, files)
                self.assertEqual(result, Result.skipped("no migrations to judge"))
        with temp_project({"src/main.py": "", **ci("squawk schema.sql")}) as root:
            self.assertEqual(
                run_check(migration_safety, make_context(root)), Result.skipped("not applicable to Python")
            )

    def test_several_migrations_are_counted(self) -> None:
        files = {
            "migrations/V2__amounts.sql": "alter table orders add column amount integer;\n",
            **ci("squawk migrations/*.sql"),
        }
        result = run_in_layout(self, LAYOUT, migration_safety, files)
        self.assertEqual(result, Result.passed("CI checks the 2 migration files for unsafe changes with squawk"))

    def test_what_could_not_be_read_makes_the_answer_unknown(self) -> None:
        def answer(**fields: object) -> ToolAnswer:
            # The test passes fields of any type.
            return ToolAnswer(aspect=MIGRATIONS, language="SQL", level=LINTED, **fields)  # type: ignore[arg-type]

        # Unknown whether there are migrations (a source unread), or whether CI checks them (CI unread).
        unread = answer(answer=Answer.NO, unknown_definitions=("db/: not read",))
        self.assertEqual(
            judge_migration_safety(unread, allow_unknown=False),
            unknown("whether there are migrations", ("db/: not read",)),
        )
        self.assertEqual(judge_migration_safety(unread, allow_unknown=True), Result.skipped("no migrations to judge"))
        unchecked = answer(
            answer=Answer.UNKNOWN,
            defined=(("squawk", ("migrations/V1__orders.sql",)),),
            unknowns=("ci.yml",),
            known=(KnownTool(name="squawk", can={LINTED: "squawk"}),),
        )
        self.assertEqual(
            judge_migration_safety(unchecked, allow_unknown=False),
            unknown("whether CI checks the migrations for unsafe changes", ("ci.yml",)),
        )
        failed = judge_migration_safety(unchecked, allow_unknown=True)
        self.assertEqual((failed.status, failed.details), (Status.FAIL, ("consider running squawk",)))

    def test_a_language_no_tool_checks_is_skipped_naming_it(self) -> None:
        impossible = ToolAnswer(aspect=MIGRATIONS, language="SQL", level=LINTED, answer=Answer.IMPOSSIBLE)
        self.assertEqual(
            judge_migration_safety(impossible, allow_unknown=False),
            Result.skipped("no known tool checks SQL migrations"),
        )
