"""The SQL profile's rules, as the generic checks apply them."""

from __future__ import annotations

import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.committed_artifacts import committed_artifacts
from project_validator.checks.dependency_management import dependency_management
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.sql import DBT_OUTPUTS, SQL_ECOSYSTEM, engine_version
from project_validator.facts import Setting
from tests.support import ci, make_context, run_as, run_in_layout, temp_project, uses

SQL = frozenset({"SQL"})
PYTHON_PROJECT = {
    "pyproject.toml": '[project]\nname = "app"\n',
    "app.py": "",
    "schema.sql": "create table t (id int);\n",
}
SCHEMA_TESTS = {
    "models/schema.yml": "models:\n  - name: orders\n    columns:\n      - name: id\n        tests: [unique]"
}
SINGULAR_TEST = {"tests/assert_amounts.sql": "select * from {{ ref('orders') }} where amount < 0\n"}
PGTAP_TEST = {"tests/orders.sql": "BEGIN;\nSELECT plan(1);\nSELECT has_table('orders');\nROLLBACK;\n"}
PACKAGES = {"packages.yml": "packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n"}
LOCK = {"package-lock.yml": "packages:\n  - package: dbt-labs/dbt_utils\n    version: 1.3.0\n"}
PRE_COMMIT = {
    ".pre-commit-config.yaml": (
        "repos:\n  - repo: https://github.com/sqlfluff/sqlfluff\n    rev: 3.3.0\n    hooks:\n"
        "      - id: sqlfluff-lint\n"
    )
}


def _languages(files: dict[str, str]) -> frozenset[str]:
    with temp_project(files) as root:
        return make_context(root).structure.languages


class RecognitionTests(unittest.TestCase):
    def test_sql_files_alone_are_not_an_ecosystem(self) -> None:
        self.assertEqual(_languages(PYTHON_PROJECT), frozenset({"Python"}))
        with temp_project({"schema.sql": "", "backend/migrations/0001_init.py": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual(structure.languages, frozenset({"Python"}))
        self.assertEqual(structure.unrecognised_suffixes, ((".sql", 1),))

    def test_a_dbt_project_is_sql(self) -> None:
        with temp_project({"dbt_project.yml": "name: shop\n", "models/orders.sql": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual(structure.languages, SQL)
        self.assertEqual(structure.build_systems, frozenset({"dbt"}))
        self.assertEqual(structure.unrecognised_suffixes, ())

    def test_configured_sql_tooling_shows_intent(self) -> None:
        for files in (
            {".sqlfluff": "[sqlfluff]\ndialect = postgres\n"},
            {"pyproject.toml": '[project]\nname = "app"\n\n[tool.sqlfluff]\ndialect = "postgres"\n'},
            {"setup.cfg": "[sqlfluff]\ndialect = postgres\n"},
            {".sqlfmt.toml": "[tool.sqlfmt]\n"},
            {"sqlc.yaml": "version: '2'\n"},
            {"flyway.conf": "flyway.locations=filesystem:migrations\n"},
            {"liquibase.properties": "changeLogFile=db/changelog.xml\n"},
            {"atlas.hcl": 'env "local" {}\n'},
        ):
            with self.subTest(files=list(files)):
                self.assertIn("SQL", _languages({**PYTHON_PROJECT, **files}))

    def test_migrations_and_sql_tests_show_intent(self) -> None:
        for path in (
            "migrations/V1__init.sql",
            "db/migrate/20240101_init.sql",
            "db/migrations/0001_init.sql",
            "sql/V2_1__add_index.sql",
            "sql/R__orders_view.sql",
        ):
            with self.subTest(path=path):
                self.assertEqual(_languages({path: "create table t (id int);\n"}), SQL)
        self.assertEqual(_languages(PGTAP_TEST), SQL)
        self.assertEqual(_languages({"tests/orders.sql": "select 1;\n"}), frozenset())
        self.assertEqual(_languages({"sql/init.sql": "", "docs/migrations.md": ""}), frozenset())


class SqlTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, SQL_ECOSYSTEM)

    def test_sqlfluff_lint_and_sqlfmt_check_enforce_the_formatting(self) -> None:
        for command in ("sqlfluff lint .", "sqlfmt --check models", "sqlfmt --diff models"):
            with self.subTest(command=command):
                self.assertEqual(self._run(code_formatting, ci(command)).status, Status.PASS)
        for command in ("sqlfluff fix .", "sqlfluff format .", "sqlfmt models"):
            with self.subTest(command=command):
                self.assertEqual(self._run(code_formatting, ci(command)).status, Status.FAIL)
        hooks = {**PRE_COMMIT, **ci("pre-commit run --all-files")}
        self.assertEqual(self._run(code_formatting, hooks).status, Status.PASS)
        self.assertEqual(self._run(static_analysis, hooks).status, Status.PASS)

    def test_sqlfluff_lints_with_the_configuration_it_finds(self) -> None:
        own = {
            ".sqlfluff": "[sqlfluff]\ndialect = postgres\n\n[sqlfluff:rules:capitalisation.keywords]\n"
            "capitalisation_policy = lower\n"
        }
        self.assertEqual(
            self._run(static_analysis, {**own, **ci("sqlfluff lint .")}), Result.passed("sqlfluff (.sqlfluff) runs")
        )
        # A shared configuration file, in a project that is Python's too.
        shared = {
            "dbt_project.yml": "name: shop\n",
            "models/a.sql": "",
            "pyproject.toml": '[tool.sqlfluff]\ndialect = "postgres"\n',
        }
        with temp_project({**shared, **ci("sqlfluff lint .")}) as root:
            result = static_analysis.run(make_context(root))
        self.assertIn("sqlfluff (pyproject.toml) runs", result.message)
        # Without a configuration, sqlfluff lints with the dialect the command names.
        result = self._run(static_analysis, ci("sqlfluff lint --dialect postgres ."))
        self.assertEqual(result, Result.passed("sqlfluff runs"))

    def test_the_sqlfluff_settings_are_read(self) -> None:
        text = (
            "[sqlfluff]\ndialect = postgres\n\n[sqlfluff:rules:capitalisation.keywords]\ncapitalisation_policy = lower"
        )
        with temp_project({"dbt_project.yml": "name: shop\n", "models/a.sql": "", ".sqlfluff": text}) as root:
            found = {setting.key: setting.value for setting in make_context(root).facts.where(Setting, tool="sqlfluff")}
        self.assertEqual(found, {"dialect": "postgres", "rules.capitalisation.keywords.capitalisation_policy": "lower"})

    def test_squawk_sqlc_tsqllint_and_dbt_parse_are_analysis(self) -> None:
        for command in ("squawk **/*.sql", "sqlc vet", "tsqllint .", "dbt parse", "dbt compile"):
            with self.subTest(command=command):
                self.assertEqual(self._run(static_analysis, ci(command)).status, Status.PASS)
        self.assertEqual(self._run(static_analysis, ci("dbt run", "sqlc generate")).status, Status.FAIL)

    def test_dbt_test_runs_the_schema_and_singular_tests(self) -> None:
        self.assertEqual(self._run(tests_run, {**SCHEMA_TESTS, **ci("dbt test")}).status, Status.PASS)
        self.assertEqual(self._run(tests_run, {**SINGULAR_TEST, **ci("dbt deps", "dbt build")}).status, Status.PASS)
        data_tests = {"models/orders.yml": "models:\n  - name: orders\n    data_tests:\n      - row_count\n"}
        self.assertEqual(self._run(tests_run, {**data_tests, **ci("dbt test")}).status, Status.PASS)
        no_tests = {"models/schema.yml": "version: 2\nmodels:\n  - name: orders\n    description: Orders.\n"}
        self.assertEqual(self._run(tests_run, {**no_tests, **ci("dbt test")}).status, Status.FAIL)
        plain_query = {"tests/count.sql": "select count(*) from orders\n", **ci("dbt test")}
        self.assertEqual(self._run(tests_run, plain_query).status, Status.FAIL)
        self.assertEqual(self._run(tests_run, {**SCHEMA_TESTS, **ci("dbt run")}).status, Status.FAIL)
        # A YAML file that does not parse may hold tests: unknown.
        broken = {"models/schema.yml": "models: [", **ci("dbt test")}
        self.assertEqual(self._run(tests_run, broken).status, Status.UNKNOWN)

    def test_pg_prove_runs_the_pgtap_tests(self) -> None:
        self.assertEqual(self._run(tests_run, {**PGTAP_TEST, **ci("pg_prove tests/*.sql")}).status, Status.PASS)
        self.assertEqual(self._run(tests_run, ci("pg_prove tests/*.sql")).status, Status.FAIL)

    def test_dbt_packages_are_locked_by_the_package_lock(self) -> None:
        self.assertEqual(self._run(dependency_management, {**PACKAGES, **LOCK}).status, Status.PASS)
        result = self._run(dependency_management, PACKAGES)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("package-lock.yml", " ".join(result.details))
        self.assertEqual(
            self._run(dependency_management, {"dependencies.yml": "packages:\n  - local: ../shared\n"}).status,
            Status.WARN,
        )
        self.assertEqual(self._run(dependency_management, {}).status, Status.PASS)

    def test_a_dbt_project_ignores_what_dbt_writes(self) -> None:
        ignoring = {".gitignore": "target/\ndbt_packages/\nlogs/\n"}
        self.assertEqual(run_in_layout(self, "dbt project", vcs_ignore, ignoring).status, Status.PASS)
        result = run_in_layout(self, "dbt project", vcs_ignore, {".gitignore": "target/\n"})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(
            run_in_layout(self, "dbt project", committed_artifacts, {"target/manifest.json": "{}"}).status, Status.FAIL
        )
        self.assertEqual(run_in_layout(self, "dbt project", committed_artifacts, {}).status, Status.PASS)

    def test_migrations_have_no_outputs(self) -> None:
        self.assertEqual(run_in_layout(self, "SQL migrations", committed_artifacts, {}).status, Status.SKIP)
        self.assertEqual(
            run_in_layout(self, "SQL migrations", vcs_ignore, {".gitignore": "*.log\n"}).status, Status.SKIP
        )

    def test_ci_usage(self) -> None:
        for text in ("dbt build --profiles-dir .", "sqlfluff lint models", "pg_prove tests/*.sql", "flyway migrate"):
            with self.subTest(text=text):
                self.assertTrue(uses(SQL_ECOSYSTEM, text))
        self.assertFalse(uses(SQL_ECOSYSTEM, "npm test"))


class PlatformTests(unittest.TestCase):
    def test_an_image_names_an_engine_and_its_version(self) -> None:
        for image, expected in (
            ("postgres:16", "PostgreSQL 16"),
            ("postgres:16.4-alpine", "PostgreSQL 16.4"),
            ("docker.io/library/postgres:17", "PostgreSQL 17"),
            ("postgis/postgis:16-3.4", "PostgreSQL 16"),
            ("mysql:8.4", "MySQL 8.4"),
            ("mariadb:11", "MariaDB 11"),
            ("mcr.microsoft.com/mssql/server:2022-latest", "SQL Server 2022"),
            ("cockroachdb/cockroach:v24.1.0", "CockroachDB 24.1.0"),
            ("postgres:latest", "PostgreSQL"),
            ("postgres", "PostgreSQL"),
            ("redis:7", None),
            ("ghcr.io/acme/app:1.0", None),
        ):
            with self.subTest(image=image):
                self.assertEqual(engine_version(image), expected)

    def test_the_platforms_are_the_engine_versions_whatever_the_os(self) -> None:
        def workflow(*images: str) -> dict[str, str]:
            jobs = "\n".join(
                f"  test{n}:\n    runs-on: ubuntu-latest\n    services:\n      db:\n        image: {image}\n"
                f"    steps:\n      - run: dbt build\n"
                for n, image in enumerate(images)
            )
            return {".github/workflows/ci.yml": f"jobs:\n{jobs}"}

        result = run_as(self, platform_matrix, workflow("postgres:16", "postgres:17"), SQL_ECOSYSTEM)
        self.assertEqual(result.status, Status.PASS, result.message)
        self.assertIn(
            "CI covers 2 database engine versions (PostgreSQL 16, PostgreSQL 17), whatever the OS", result.message
        )
        result = run_as(self, platform_matrix, workflow("postgres:16", "mysql:8.4"), SQL_ECOSYSTEM)
        self.assertEqual(result.status, Status.PASS)
        result = run_as(self, platform_matrix, workflow("postgres:16", "redis:7"), SQL_ECOSYSTEM)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("expected at least 2 database engine versions (found 1)", result.message)
        self.assertEqual(run_as(self, platform_matrix, ci("dbt build"), SQL_ECOSYSTEM).status, Status.FAIL)


class DbtOutputTests(unittest.TestCase):
    def test_dbt_s_folders_at_the_root(self) -> None:
        """dbt writes target/ at the project's root, not models/target/ (#913)."""
        target = DBT_OUTPUTS[0]
        self.assertEqual((target.name, target.artifacts), ("dbt's target directory", ("/target/",)))
