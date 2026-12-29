"""The GraphQL profile: schemas and operations, validated by graphql-inspector or GraphQL Code Generator, linted by
graphql-schema-linter or graphql-eslint, formatted by prettier, and diffed by graphql-inspector or rover."""

from __future__ import annotations

import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.schema_compatibility import schema_compatibility
from emptyproof.checks.schema_validation import schema_validation
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.core import Result, Status
from emptyproof.ecosystems.graphql import GRAPHQL_ECOSYSTEM
from tests.layouts.graphql import OPERATION, SCHEMA
from tests.support import LayoutTestCase, ci, github_action, make_context, temp_project, uses

LAYOUT = "GraphQL schema"
VALIDATED = "CI validates the documents against their schemas with {}"
COMPATIBLE = "CI checks the schemas for breaking changes with {}"
VALIDATE = "npx --yes @graphql-inspector/cli validate 'operations/**/*.graphql' schema/schema.graphql"


def _formats(files: dict[str, str]) -> tuple[frozenset[str], frozenset[str]]:
    with temp_project(files) as root:
        structure = make_context(root).structure
    return structure.languages, structure.formats


class RecognitionTests(unittest.TestCase):
    def test_a_schema_makes_a_graphql_project_and_its_operations_count(self) -> None:
        for files in (
            {"schema/schema.graphql": SCHEMA, "operations/catalog.graphql": OPERATION},
            {"api/types.graphqls": SCHEMA},
            {"api/shop.gql": "extend type Query {\n  total: Int!\n}\n"},
            {"schema.graphql": "", "queries/catalog.graphql": OPERATION},
            {".graphqlrc.yml": "schema: https://api.example.com/graphql\n", "queries/catalog.graphql": OPERATION},
        ):
            with self.subTest(files=sorted(files)):
                self.assertEqual(_formats(files)[1] - {"YAML"}, frozenset({"GraphQL"}))
        self.assertEqual((GRAPHQL_ECOSYSTEM.kind, GRAPHQL_ECOSYSTEM.toolchain), ("format", None))

    def test_operations_alone_make_nothing(self) -> None:
        # A client's queries, with no schema in the repository and no GraphQL Config naming one.
        with temp_project({"queries/catalog.graphql": OPERATION, "README.md": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual(structure.formats, frozenset())
        self.assertIn((".graphql", 1), structure.unrecognised_suffixes)

    def test_a_field_named_type_is_no_definition(self) -> None:
        operation = "query Items {\n  items {\n    type: kind\n    schema\n  }\n}\n"
        self.assertEqual(_formats({"queries/items.graphql": operation})[1], frozenset())

    def test_ci_usage(self) -> None:
        for text in (
            "graphql-inspector diff main:schema.graphql schema.graphql",
            "@graphql-inspector/cli validate 'src/**/*.graphql' schema.graphql",
            "graphql-codegen --config codegen.ts",
            "graphql-schema-linter schema.graphql",
            "rover graph check shop@current --schema schema.graphql",
            "uses: graphql-hive/graphql-inspector@master",
            "uses: kamilkisiela/graphql-inspector@master",
        ):
            with self.subTest(text=text):
                self.assertTrue(uses(GRAPHQL_ECOSYSTEM, text))
        self.assertFalse(uses(GRAPHQL_ECOSYSTEM, "npm test"))


class GraphQLTests(LayoutTestCase, layout=LAYOUT):
    def test_the_operations_are_validated_against_the_schema(self) -> None:
        for line, tool in (
            (VALIDATE, "graphql-inspector"),
            ("graphql-inspector introspect schema/schema.graphql --write schema.json", "graphql-inspector"),
            ("npx graphql-codegen --config codegen.ts", "graphql-codegen"),
            ("npx @graphql-codegen/cli", "graphql-codegen"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._run(schema_validation, ci(line)), Result.passed(VALIDATED.format(tool)))
        self.assertEqual(self._run(schema_validation, ci("graphql-schema-linter schema")).status, Status.FAIL)

    def test_a_diff_fails_on_breaking_changes(self) -> None:
        for line, tool in (
            ("graphql-inspector diff main:schema/schema.graphql schema/schema.graphql", "graphql-inspector"),
            ("rover graph check shop@current --schema schema/schema.graphql", "rover"),
            ("rover subgraph check shop@current --name catalog --schema schema/schema.graphql", "rover"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._run(schema_compatibility, ci(line)), Result.passed(COMPATIBLE.format(tool)))
        # A diff builds both schemas, so it validates too; a validation is no diff.
        diff = ci("graphql-inspector diff main:schema/schema.graphql schema/schema.graphql")
        self.assertEqual(self._run(schema_validation, diff).status, Status.PASS)
        self.assertEqual(self._run(schema_compatibility, ci(VALIDATE)).status, Status.FAIL)
        self.assertEqual(self._run(schema_compatibility, ci("rover graph publish shop@current")).status, Status.FAIL)

    def test_the_inspector_action_diffs_unless_told_not_to_fail(self) -> None:
        action = github_action("graphql-hive/graphql-inspector@master", schema="main:schema/schema.graphql")
        self.assertEqual(self._run(schema_compatibility, action), Result.passed(COMPATIBLE.format("graphql-inspector")))
        self.assertEqual(self._run(schema_validation, action).status, Status.PASS)
        old = github_action("kamilkisiela/graphql-inspector@master", schema="main:schema/schema.graphql")
        self.assertEqual(self._run(schema_compatibility, old).status, Status.PASS)
        annotating = github_action("graphql-hive/graphql-inspector@master", **{"fail-on-breaking": "false"})
        self.assertEqual(self._run(schema_compatibility, annotating).status, Status.FAIL)

    def test_the_schema_is_linted(self) -> None:
        # It reads the schema, not the operations: the gate covers part of the code (#333); `**/` also matches schema/*.
        reaches = (
            "no run reaches operations/ (7 lines, 32% of the GraphQL lines)",
            "make its runs reach operations/ too",
        )
        linted = self._run(static_analysis, ci("graphql-schema-linter 'schema/**/*.graphql'"))
        self.assertEqual(linted.status, Status.FAIL)
        self.assertEqual(
            (linted.message, linted.details), ("graphql-schema-linter runs, but not on all the code", reaches)
        )
        with_rules = {
            ".graphql-schema-linterrc": '{ "rules": ["types-have-descriptions"] }',
            **ci("graphql-schema-linter schema"),
        }
        configured = self._run(static_analysis, with_rules)
        self.assertEqual(
            configured.message, "graphql-schema-linter (.graphql-schema-linterrc) runs, but not on all the code"
        )
        # It reads the schema, not the operations: the gate covers part of the code (#333).
        self.assertEqual(configured.details, reaches)
        self.assertEqual(self._run(static_analysis, ci("prettier --check .")).status, Status.FAIL)

    def test_eslint_lints_graphql_with_its_plugin(self) -> None:
        # An eslint configuration file is JavaScript, so that project has two ecosystems; a package.json alone is not.
        config = (
            'import graphql from "@graphql-eslint/eslint-plugin";\nexport default [graphql.configs["flat/schema"]];\n'
        )
        with_plugin = {"eslint.config.mjs": config, **ci("npx eslint .")}
        self.assertIn("GraphQL: graphql-eslint runs", self._run(static_analysis, with_plugin).message)
        package = '{ "devDependencies": { "@graphql-eslint/eslint-plugin": "^4.0.0" } }\n'
        with_dependency = {"package.json": package, **ci("npx eslint .")}
        self.assertEqual(self._run(static_analysis, with_dependency), Result.passed("graphql-eslint runs"))
        without = {"eslint.config.mjs": "export default [];\n", **ci("npx eslint .")}
        self.assertIn("GraphQL: no static analyzer runs", self._run(static_analysis, without).message)

    def test_prettier_formats_the_schema(self) -> None:
        self.assertEqual(self._run(code_formatting, ci("npx prettier --check .")).status, Status.PASS)
        self.assertEqual(self._run(code_formatting, ci("npx prettier --write .")).status, Status.FAIL)
