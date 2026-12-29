"""GraphQL schemas and operations, judged as a format.

Operations-only `.graphql` files count once a schema or GraphQL Config file shows the project uses GraphQL. CI should
validate operations against the schema, lint and format it, and check it for breaking changes. `schema-declared` and
`schema-examples` do not apply: a schema names no dialect, and nothing checks examples.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath

from emptyproof.core import Project
from emptyproof.ecosystems.javascript import ESLINT_CONFIG_FILES, PACKAGE_JSON
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Facts, Setting
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.expansion import Action
from emptyproof.facts.schema import compatibility_checked, compatibility_checker, validated, validator
from emptyproof.facts.settings import SettingsReader, file_reader, matched_settings
from emptyproof.facts.tools import Run, combined, defined_by, starts, when
from emptyproof.tools.prettier import prettier_tool

GRAPHQL = "GraphQL"
GRAPHQL_ONLY = frozenset({GRAPHQL})

_SUFFIXES = (".graphql", ".gql", ".graphqls")
_SCHEMA_NAMES = frozenset({"schema.graphql", "schema.gql"})
_CONFIG = re.compile(r"^(?:\.graphqlrc(?:\.\w+)?|graphql\.config\.\w+)$")
# A type system definition at a line start: in schemas, not operations (a field named `type` is never followed by a
# name).
_DEFINITION = re.compile(
    r"^\s*(?:extend\s+)?(?:(?:scalar|type|interface|union|enum|input)\s+[A-Za-z_]\w*|schema\s*[{@]|directive\s*@)",
    re.MULTILINE,
)


def graphql_project(project: Project) -> frozenset[str]:
    """Whether the project holds a GraphQL schema or a GraphQL Config file."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _SCHEMA_NAMES or name.endswith(".graphqls") or _CONFIG.match(name):
            return GRAPHQL_ONLY
        if name.endswith(_SUFFIXES) and _DEFINITION.search(project.read_head(path)):
            return GRAPHQL_ONLY
    return frozenset()


GRAPHQL_ECOSYSTEM = Ecosystem(
    label="GraphQL",
    links={"GraphQL": "https://graphql.org/"},
    kind="format",
    languages=GRAPHQL_ONLY,
    source_suffixes={".graphqls": GRAPHQL},
    # Operations documents count once a schema is found.
    ambiguous_suffixes={".graphql": GRAPHQL, ".gql": GRAPHQL},
    detect=graphql_project,
    ci_programs=(
        ("graphql-inspector",),
        ("@graphql-inspector/cli",),
        ("graphql-codegen",),
        ("@graphql-codegen/cli",),
        ("gql-gen",),
        ("graphql-schema-linter",),
        ("rover",),
    ),
    ci_usage=re.compile(r"(?<![\w-])(?:graphql-hive|kamilkisiela)/graphql-inspector\b"),
)

GRAPHQL_SCHEMA_LINTER_SETTINGS = file_reader("graphql-schema-linter", (".graphql-schema-linterrc",))


# --- Validation and compatibility -----------------------------------------------------------------------------------

_INSPECTOR = (("graphql-inspector",), ("@graphql-inspector/cli",))


def _inspector(*subcommands: str) -> tuple[tuple[str, ...], ...]:
    return tuple((*program, subcommand) for program in _INSPECTOR for subcommand in subcommands)


# `validate` checks operations against the schema; `introspect` and `diff` fail on an invalid schema; `diff` also
# fails on a breaking change.
GRAPHQL_INSPECTOR = combined(
    validator(
        name="graphql-inspector",
        languages=GRAPHQL_ONLY,
        how="graphql-inspector validate 'operations/**/*.graphql' schema.graphql",
        validates=when(starts(*_inspector("validate", "introspect", "diff")), validated),
    ),
    compatibility_checker(
        name="graphql-inspector",
        languages=GRAPHQL_ONLY,
        how="graphql-inspector diff <main branch's schema> schema.graphql (or graphql-hive/graphql-inspector)",
        checks=when(starts(*_inspector("diff")), compatibility_checked),
    ),
)
# GraphQL Code Generator fails on an invalid document.
GRAPHQL_CODEGEN = validator(
    name="graphql-codegen",
    languages=GRAPHQL_ONLY,
    how="graphql-codegen --config codegen.ts",
    validates=when(starts(("graphql-codegen",), ("@graphql-codegen/cli",), ("gql-gen",)), validated),
)
# rover checks a schema against Apollo Studio's graph and the operations it has seen.
ROVER = compatibility_checker(
    name="rover",
    languages=GRAPHQL_ONLY,
    how="rover graph check <graph>@<variant> --schema schema.graphql (or rover subgraph check)",
    checks=when(starts(("rover", "graph", "check"), ("rover", "subgraph", "check")), compatibility_checked),
)


def _graphql_inspector_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """The action diffs the `schema` input (`main:schema.graphql`: the file, against its version on `main`); with
    `fail-on-breaking: false` it only annotates."""
    if inputs.get("fail-on-breaking", "true").strip().lower() == "false":
        return ()
    return (("graphql-inspector", "diff", *(word.rpartition(":")[2] for word in inputs.get("schema", "").split())),)


GRAPHQL_INSPECTOR_ACTION = Action(name="graphql-hive/graphql-inspector", runs=_graphql_inspector_action)
GRAPHQL_INSPECTOR_ACTION_OLD = Action(name="kamilkisiela/graphql-inspector", runs=_graphql_inspector_action)


# --- Analysis -------------------------------------------------------------------------------------------------------

# graphql-schema-linter enables every rule by default; `.graphql-schema-linterrc` chooses.
GRAPHQL_SCHEMA_LINTER = analyzer(
    name="graphql-schema-linter",
    languages=GRAPHQL_ONLY,
    how="graphql-schema-linter 'schema/**/*.graphql'",
    analyses=when(starts(("graphql-schema-linter",)), analysed),
    rules=defined_by(files=(GRAPHQL_SCHEMA_LINTER_SETTINGS.name,)),
)

# eslint lints GraphQL with @graphql-eslint/eslint-plugin, named in its configuration or package.json.
_GRAPHQL_PLUGIN = re.compile(r"@graphql-eslint/(?:eslint-plugin|[\w-]+)\b|\bplugin:@graphql-eslint/")
GRAPHQL_ESLINT_RULES = SettingsReader(
    name="graphql-eslint",
    files=(*ESLINT_CONFIG_FILES, PACKAGE_JSON),
    read=lambda path, text: matched_settings("eslint", path, text, {"graphql plugin": (_GRAPHQL_PLUGIN, True)}),
)


def _graphql_eslint(command: Command, facts: Facts) -> Run | None:
    if not starts(("eslint",))(command):
        return None
    read = facts.where(Setting, tool="eslint", key="graphql plugin")
    return analysed(read=read) if read else None


GRAPHQL_ESLINT = analyzer(
    name="graphql-eslint",
    languages=GRAPHQL_ONLY,
    how="eslint with @graphql-eslint/eslint-plugin",
    analyses=_graphql_eslint,
    reads=(GRAPHQL_ESLINT_RULES.name,),
)


# --- Formatting -----------------------------------------------------------------------------------------------------

# prettier formats GraphQL; the JavaScript profile reads its configuration.
PRETTIER = prettier_tool(GRAPHQL_ONLY)
