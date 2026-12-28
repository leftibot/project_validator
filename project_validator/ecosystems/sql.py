"""SQL: dbt projects, migrations and database tests, judged by CI's tools: sqlfluff and sqlfmt (formatting, linting),
squawk, sqlc and dbt parse (analysis), dbt test and pgTAP (tests), and squawk, `atlas migrate lint` or `liquibase
checks run` for migration safety (locks on busy tables, dropped columns).

Most services have a schema.sql, so `.sql` alone is no ecosystem: it counts once the project works in SQL
(`sql_project`): dbt, SQL tooling configured, a migration tool or directory, or SQL tests.

dbt is the only build system: its project is a unit, target/, dbt_packages/ and logs/ are outputs, and package-lock.yml
locks its packages. The platforms are the database engine versions CI tests against (`postgres:16`), whatever the OS.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from project_validator import yaml_support
from project_validator.build_systems.model import standalone_package
from project_validator.core import Project
from project_validator.ecosystems.model import BuildSystem, Ecosystem, subcommands
from project_validator.facts import Fact, Origin
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.axes import ToolchainAxis
from project_validator.facts.dependencies import PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.jobs import Job
from project_validator.facts.migrations import is_migration, migration_linter, migrations_linted
from project_validator.facts.outputs import BuildOutput, directory_output
from project_validator.facts.settings import SettingsReader, ini_settings, toml_settings, unreadable
from project_validator.facts.testing import TestFile, TestFiles, of_the_compiled_code, test_runner, tested, tests_of
from project_validator.facts.tools import combined, defined_by, either, starts, when

SQL = "SQL"
SQL_LANGUAGE = frozenset({SQL})

# --- dbt

DBT_PROJECT = "dbt_project.yml"
DBT = BuildSystem(name="dbt", files=(DBT_PROJECT,), languages=SQL_LANGUAGE, standalone=standalone_package)


def _dbt_output(name: str, what: str) -> BuildOutput:
    return directory_output(
        name,
        languages=SQL_LANGUAGE,
        build_systems=frozenset({DBT.name}),
        rooted=True,
        name=f"dbt's {name} directory",
        hint=f"ignore {name}/, {what}",
    )


DBT_OUTPUTS = (
    _dbt_output("target", "where dbt compiles and writes its artifacts"),
    _dbt_output("dbt_packages", "where dbt deps installs the packages"),
    _dbt_output("logs", "where every dbt command logs"),
)

# --- sqlfluff: formats and lints, from one configuration

SQLFLUFF = "sqlfluff"


def _sqlfluff_section(section: str) -> str | None:
    """`[sqlfluff]` holds top-level settings, `[sqlfluff:rules:...]` the rules'; other sections are not sqlfluff's."""
    if section == SQLFLUFF:
        return ""
    return section.removeprefix(f"{SQLFLUFF}:").replace(":", ".") + "." if section.startswith(f"{SQLFLUFF}:") else None


def _read_sqlfluff(path: str, text: str) -> Iterator[Fact]:
    if path.endswith("pyproject.toml"):
        return toml_settings(SQLFLUFF, path, text, "tool", SQLFLUFF)
    return ini_settings(SQLFLUFF, path, text, _sqlfluff_section)


SQLFLUFF_SETTINGS = SettingsReader(
    name=SQLFLUFF, files=(".sqlfluff", "pyproject.toml", "setup.cfg", "tox.ini"), read=_read_sqlfluff
)
# sqlfluff's configuration: `.sqlfluff`, or a `[tool.sqlfluff]` (`[sqlfluff]`) table in a shared file.
_SQLFLUFF_CONFIGURATION = defined_by(named=(".sqlfluff",), settings=(SQLFLUFF,))

# `sqlfluff lint` fails on what its rules (layout included) would change; `fix` and `format` rewrite. Pre-commit
# hooks: `sqlfluff-lint`, `sqlfluff-fix`.
SQLFLUFF_TOOL = combined(
    format_tool(
        name=SQLFLUFF,
        languages=SQL_LANGUAGE,
        can={Enforcement.CHECK: "sqlfluff lint .", Enforcement.APPLY: "sqlfluff fix ."},
        formats=either(
            flagged(("sqlfluff", "lint"), ("sqlfluff-lint",), applies=()),
            flagged(("sqlfluff", "fix"), ("sqlfluff", "format"), ("sqlfluff-fix",), checks=()),
        ),
        style=_SQLFLUFF_CONFIGURATION,
        reads=(SQLFLUFF,),
    ),
    analyzer(
        name=SQLFLUFF,
        languages=SQL_LANGUAGE,
        how="sqlfluff lint (dialect and rules in .sqlfluff or [tool.sqlfluff])",
        analyses=when(starts(("sqlfluff", "lint"), ("sqlfluff-lint",)), analysed),
        rules=_SQLFLUFF_CONFIGURATION,
        reads=(SQLFLUFF,),
    ),
)
# sqlfmt formats dbt SQL; `--check` (or `--diff`) fails on a file it would change.
SQLFMT = format_tool(
    name="sqlfmt",
    languages=SQL_LANGUAGE,
    can={Enforcement.CHECK: "sqlfmt --check .", Enforcement.APPLY: "sqlfmt ."},
    formats=flagged(("sqlfmt",), checks=("--check", "--diff")),
    style=defined_by(named=(".sqlfmt.toml",)),
)

# --- analysis

# squawk lints Postgres migrations for locking and destructive changes: both analysis and migration safety. Its npm
# package is squawk-cli.
_SQUAWK = starts(("squawk",), ("squawk-cli",))
SQUAWK = combined(
    analyzer(name="squawk", languages=SQL_LANGUAGE, how="squawk migrations/*.sql", analyses=when(_SQUAWK, analysed)),
    migration_linter(
        name="squawk",
        languages=SQL_LANGUAGE,
        how="squawk migrations/*.sql (or sbdchd/squawk-action with fail-on-violations: true)",
        checks=when(_SQUAWK, migrations_linted),
    ),
)
# atlas migrate lint checks new migrations against a dev database; liquibase checks run runs a changelog's policy
# checks.
ATLAS_LINT = migration_linter(
    name="atlas migrate lint",
    languages=SQL_LANGUAGE,
    how="atlas migrate lint --dir file://migrations --dev-url <dev database> (or ariga/atlas-action/migrate/lint)",
    checks=when(starts(("atlas", "migrate", "lint")), migrations_linted),
)
LIQUIBASE_CHECKS = migration_linter(
    name="liquibase checks",
    languages=SQL_LANGUAGE,
    how="liquibase checks run --changelog-file <changelog>",
    checks=when(starts(("liquibase", "checks", "run")), migrations_linted),
)


def _squawk_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """squawk-action runs squawk on its `pattern` (or `files`); it fails the job only with `fail-on-violations`."""
    if inputs.get("fail-on-violations", "false").strip().lower() != "true":
        return ()
    targets = inputs.get("files", "").split() or [inputs.get("pattern", "migrations/*.sql")]
    return (("squawk", *targets),)


SQUAWK_ACTION = Action(name="sbdchd/squawk-action", runs=_squawk_action)
ATLAS_LINT_ACTION = Action(
    name="ariga/atlas-action/migrate/lint",
    runs=lambda inputs: (("atlas", "migrate", "lint", "--dir", inputs.get("dir", "file://migrations")),),
)

ANALYZERS = (
    analyzer(name="sqlc vet", languages=SQL_LANGUAGE, how="sqlc vet", analyses=when(starts(("sqlc", "vet")), analysed)),
    analyzer(name="tsqllint", languages=SQL_LANGUAGE, how="tsqllint .", analyses=when(starts(("tsqllint",)), analysed)),
    # dbt parse (and compile) resolve every ref, source and macro, and read the YAML.
    analyzer(
        name="dbt parse",
        languages=SQL_LANGUAGE,
        how="dbt parse",
        analyses=when(starts(("dbt", "parse"), ("dbt", "compile")), analysed),
    ),
)

# --- tests

_DBT_TEST_KEYS = frozenset({"tests", "data_tests", "unit_tests"})
DBT_SCHEMA_TESTS = "dbt schema tests (tests: in the models' YAML)"


def _declares_tests(value: object) -> bool:
    if isinstance(value, Mapping):
        return any((key in _DBT_TEST_KEYS and found) or _declares_tests(found) for key, found in value.items())
    return isinstance(value, list) and any(_declares_tests(item) for item in value)


def _read_dbt_tests(path: str, text: str) -> Iterator[Fact]:
    """A dbt YAML file declaring tests of models, sources, seeds or snapshots is a test file."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError as error:
        yield unreadable("dbt", path, error)
        return
    if _declares_tests(document):
        yield TestFile(origin=Origin(path=path), language=SQL, kind=DBT_SCHEMA_TESTS)


DBT_SCHEMA_TEST_FILES = SettingsReader(
    name="dbt schema tests",
    files=tuple(
        f"{directory}/*.{suffix}" for directory in ("models", "seeds", "snapshots") for suffix in ("yml", "yaml")
    ),
    read=_read_dbt_tests,
)
# A singular test: a query under tests/ selecting rows that must not exist.
DBT_SINGULAR_TESTS = TestFiles(
    name="dbt singular tests (tests/*.sql)",
    languages=SQL_LANGUAGE,
    path=re.compile(r"(?:^|/)tests/(?:.*/)?[^/]+\.sql$"),
    contains=re.compile(r"\{\{\s*(?:ref|source)\s*\("),
)
DBT_TEST = test_runner(
    name="dbt test",
    languages=SQL_LANGUAGE,
    how="dbt test (dbt build runs the tests too)",
    runs=when(starts(("dbt", "test"), ("dbt", "build")), tested),
    tests=tests_of(DBT_SCHEMA_TESTS, DBT_SINGULAR_TESTS.name),
    # An unparsable models YAML file may declare tests, so the answer is unknown.
    reads=("dbt",),
)
PGTAP_TESTS = TestFiles(
    name="pgTAP tests (SELECT plan(...) in tests/*.sql)",
    languages=SQL_LANGUAGE,
    path=re.compile(r"(?:^|/)tests?/(?:.*/)?[^/]+\.sql$"),
    contains=re.compile(r"\bSELECT\s+plan\s*\(", re.IGNORECASE),
)
# A PostgreSQL extension's tests run against the installed build, so they also test its C or C++ (upstream #276).
COMPILED_INTO_EXTENSIONS = frozenset({"C", "C++"})
# Its pg_regress tests: `test/sql/*.sql` with expected output, run by PGXS's `make installcheck`.
PG_REGRESS_TESTS = TestFiles(
    name="pg_regress tests (test/sql/*.sql)",
    languages=SQL_LANGUAGE,
    path=re.compile(r"(?:^|/)test/sql/[^/]+\.sql$"),
)
PG_REGRESS = test_runner(
    name="pg_regress",
    languages=SQL_LANGUAGE,
    how="make installcheck (PGXS's pg_regress)",
    runs=when(starts(("make", "installcheck"), ("make", "check")), tested),
    tests=tests_of(PG_REGRESS_TESTS.name),
)
# Its TAP tests: Perl scripts under `t/` that start a server, run by `make prove_installcheck` when the Makefile sets
# `TAP_TESTS = 1`.
PG_TAP_TESTS = TestFiles(
    name="PostgreSQL TAP tests (t/*.pl)",
    languages=SQL_LANGUAGE,
    path=re.compile(r"(?:^|/)t/[^/]+\.pl$"),
    contains=re.compile(r"\bPostgreSQL::Test::|\bPostgresNode\b"),
    written_in=frozenset({"Perl"}),
)
PG_TAP = test_runner(
    name="PostgreSQL TAP tests",
    languages=SQL_LANGUAGE,
    how="make prove_installcheck (PGXS's TAP tests, with TAP_TESTS = 1)",
    runs=when(starts(("make", "prove_installcheck"), ("make", "prove_check")), tested),
    tests=tests_of(PG_TAP_TESTS.name),
)
PG_EXTENSION_CODE_TESTS = tuple(
    of_the_compiled_code(runner, COMPILED_INTO_EXTENSIONS) for runner in (PG_REGRESS, PG_TAP)
)
PG_PROVE = test_runner(
    name="pg_prove",
    languages=SQL_LANGUAGE,
    how="pg_prove tests/*.sql",
    runs=when(starts(("pg_prove",)), tested),
    tests=tests_of(PGTAP_TESTS.name),
)

# --- dependencies: dbt packages

DBT_PACKAGES = "dbt packages"
_DECLARES_PACKAGES = re.compile(r"^\s*packages\s*:", re.MULTILINE)
DBT_PACKAGE_FILES = manifest_reader(
    name="dbt package requirements",
    manager=DBT_PACKAGES,
    files=("packages.yml", "dependencies.yml"),
    declares=lambda _path, text: bool(_DECLARES_PACKAGES.search(text)),
)
DBT_PACKAGE_LOCK = lockfile_reader(manager=DBT_PACKAGES, files=("package-lock.yml",))
DBT_PACKAGES_MANAGER = PackageManager(
    name=DBT_PACKAGES,
    languages=SQL_LANGUAGE,
    lock_hint="commit package-lock.yml, which dbt deps writes (dbt 1.7+) with the version of every package",
)

# --- recognition

_TOOL_FILES = (
    ".sqlfluff",
    ".sqlfmt.toml",
    "sqlc.yaml",
    "sqlc.yml",
    "sqlc.json",
    "flyway.conf",
    "flyway.toml",
    "liquibase.properties",
    "atlas.hcl",
)
# A `[tool.sqlfluff]` table in pyproject.toml, or a `[sqlfluff]` section in setup.cfg or tox.ini.
_SHARED_CONFIGURATION = {"pyproject.toml": "[tool.sqlfluff", "setup.cfg": "[sqlfluff", "tox.ini": "[sqlfluff"}


def _tooling_configured(project: Project) -> bool:
    """A SQL tool's configuration file, or its table in a shared one."""
    if any(project.exists(name) for name in _TOOL_FILES):
        return True
    return any(
        project.exists(path) and marker in project.read_text(path) for path, marker in _SHARED_CONFIGURATION.items()
    )


def _has_migrations(sql: list[str]) -> bool:
    return any(is_migration(path) for path in sql)


def _has_pgtap_tests(project: Project, sql: list[str]) -> bool:
    tests = (path for path in sql if PGTAP_TESTS.path.search(path))
    return PGTAP_TESTS.contains is not None and any(
        PGTAP_TESTS.contains.search(project.read_head(path)) for path in tests
    )


def sql_project(project: Project) -> frozenset[str]:
    """Whether the project works in SQL: SQL tooling, migrations, or SQL tests (dbt is found by its build file)."""
    if _tooling_configured(project) or _postgresql_extension(project):
        return SQL_LANGUAGE
    sql = [path for path in project.files() if path.endswith(".sql")]
    return SQL_LANGUAGE if _has_migrations(sql) or _has_pgtap_tests(project, sql) else frozenset()


_CONTROL = re.compile(r"^\s*(?:default_version|module_pathname)\s*=", re.MULTILINE)


def _postgresql_extension(project: Project) -> bool:
    """A PostgreSQL extension: a top-level `*.control` file beside its SQL scripts."""
    controls = (path for path in project.files() if "/" not in path and path.endswith(".control"))
    return any(_CONTROL.search(project.read_head(path)) for path in controls)


# Programs that show a CI job works on SQL: dbt, linters, formatters, test runners, migration tools.
CI_PROGRAMS = (
    *subcommands("dbt", "build", "test", "run", "compile", "parse", "deps", "seed"),
    ("sqlfluff",),
    ("sqlfmt",),
    ("pg_prove",),
    ("flyway",),
    ("liquibase",),
    ("atlas", "migrate"),
    ("sqlc",),
    ("squawk",),
    ("squawk-cli",),
    ("tsqllint",),
)

# --- platforms: the database engines CI tests against

# Image name (without tag) -> engine; the tag's leading version is the engine's.
_ENGINES = {
    "postgres": "PostgreSQL",
    "cimg/postgres": "PostgreSQL",
    "postgis/postgis": "PostgreSQL",
    "timescale/timescaledb": "TimescaleDB",
    "mysql": "MySQL",
    "cimg/mysql": "MySQL",
    "mariadb": "MariaDB",
    "cimg/mariadb": "MariaDB",
    "mcr.microsoft.com/mssql/server": "SQL Server",
    "cockroachdb/cockroach": "CockroachDB",
    "clickhouse/clickhouse-server": "ClickHouse",
    "clickhouse": "ClickHouse",
}
_IMAGE = re.compile(r"^(?:docker\.io/)?(?:library/)?(?P<name>[\w./-]+?)(?::(?P<tag>[\w.-]+))?$")
_TAG_VERSION = re.compile(r"v?(\d+(?:\.\d+)*)")


def engine_version(image: str) -> str | None:
    """The engine and version an image runs (`postgres:16` is "PostgreSQL 16"); the engine alone without a tag
    version; None for an unknown engine."""
    match = _IMAGE.match(image.strip())
    if match is None or (engine := _ENGINES.get(match["name"])) is None:
        return None
    version = _TAG_VERSION.match(match["tag"] or "")
    return f"{engine} {version[1]}" if version else engine


def _engines(job: Job) -> frozenset[str]:
    return frozenset(engine for image in job.services if (engine := engine_version(image)) is not None)


ENGINE_VERSIONS = ToolchainAxis(
    languages=SQL_LANGUAGE, noun="database engine version", of_job=_engines, operating_systems=False
)

SQL_ECOSYSTEM = Ecosystem(
    label=SQL,
    links={SQL: "https://en.wikipedia.org/wiki/SQL"},
    languages=SQL_LANGUAGE,
    build_systems=(DBT,),
    # An extension's control file adds no language.
    ambiguous_suffixes={".sql": SQL, ".control": None},
    detect=sql_project,
    ci_programs=CI_PROGRAMS,
    ci_usage=re.compile(r"(?<![\w-])(?:sbdchd/squawk-action|ariga/atlas-action)\b"),
)
