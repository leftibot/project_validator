"""The schema-compatibility check: CI checks schemas for breaking changes, or warns; formats with no such tool are not
asked."""

from __future__ import annotations

import unittest

from emptyproof.checks.schema_compatibility import schema_compatibility
from emptyproof.core import Result, Status
from emptyproof.facts.schema import COMPATIBILITY
from tests.support import ci, github_action, run_in_layout

CHECKED = "CI checks the schemas for breaking changes with {}"
NOT_CHECKED = (Status.FAIL, "no check for breaking schema changes found in what CI runs")


class SchemaCompatibilityTests(unittest.TestCase):
    def test_applies_to_the_formats_with_a_compatibility_checker(self) -> None:
        self.assertEqual(schema_compatibility.aspect, COMPATIBILITY)
        self.assertEqual(schema_compatibility.languages, frozenset({"JSON Schema", "OpenAPI", "Protobuf", "GraphQL"}))

    def test_json_schemas_are_diffed_against_the_base(self) -> None:
        checked = ci(
            "git fetch --depth=1 origin main && git show origin/main:schema/catalog.schema.json > /tmp/base.json",
            "npx --yes json-schema-diff /tmp/base.json schema/catalog.schema.json",
        )
        # The layout's schema is Draft 2020-12, which only Sentry's Rust crate reads (the npm package stops at it).
        result = run_in_layout(self, "JSON Schema", schema_compatibility, checked)
        self.assertEqual((result.status, result.message), NOT_CHECKED)
        self.assertIn("the npm json-schema-diff cannot read Draft 2020-12", result.details[-1])
        rust = ci(
            "cargo install json-schema-diff --locked --features build-binary",
            "git fetch --depth=1 origin main && git show origin/main:schema/catalog.schema.json > /tmp/base.json",
            "json-schema-diff /tmp/base.json schema/catalog.schema.json > /tmp/diff.jsonl",
        )
        result = run_in_layout(self, "JSON Schema", schema_compatibility, rust)
        self.assertEqual(result, Result.passed(CHECKED.format("json-schema-diff (Rust)")))
        validated = ci("check-jsonschema --schemafile schema/catalog.schema.json data/catalog.json")
        result = run_in_layout(self, "JSON Schema", schema_compatibility, validated)
        self.assertEqual((result.status, result.message), NOT_CHECKED)
        self.assertIn("consider running in CI: json-schema-diff", result.details[0])

    def test_api_descriptions_are_diffed_by_oasdiff_or_openapi_diff(self) -> None:
        for files, tool in (
            (ci("oasdiff breaking /tmp/base.yaml openapi.yaml --fail-on ERR"), "oasdiff"),
            (
                github_action(
                    "oasdiff/oasdiff-action/breaking@v0", base="origin/main:openapi.yaml", revision="HEAD:openapi.yaml"
                ),
                "oasdiff",
            ),
            (ci("openapi-diff /tmp/base.yaml openapi.yaml --fail-on-incompatible"), "openapi-diff"),
        ):
            with self.subTest(files=files):
                result = run_in_layout(self, "OpenAPI description", schema_compatibility, files)
                self.assertEqual(result, Result.passed(CHECKED.format(tool)))
        # `oasdiff diff` and `changelog` report every change without failing; openapi-diff fails only when told to.
        for line in (
            "oasdiff diff /tmp/base.yaml openapi.yaml",
            "oasdiff changelog /tmp/base.yaml openapi.yaml",
            "openapi-diff /tmp/base.yaml openapi.yaml",
            "redocly lint openapi.yaml",
        ):
            with self.subTest(line=line):
                result = run_in_layout(self, "OpenAPI description", schema_compatibility, ci(line))
                self.assertEqual((result.status, result.message), NOT_CHECKED)

    def test_protobuf_schemas_are_checked_by_buf_breaking(self) -> None:
        for files in (
            ci("buf breaking --against .git#branch=main"),
            github_action("bufbuild/buf-action@v1"),
        ):
            with self.subTest(files=files):
                result = run_in_layout(self, "Protobuf module", schema_compatibility, files)
                self.assertEqual(result, Result.passed(CHECKED.format("buf breaking")))
        for files in (ci("buf lint"), github_action("bufbuild/buf-action@v1", breaking="false")):
            with self.subTest(files=files):
                result = run_in_layout(self, "Protobuf module", schema_compatibility, files)
                self.assertEqual((result.status, result.message), NOT_CHECKED)

    def test_a_format_with_no_compatibility_checker_is_not_asked(self) -> None:
        for layout in ("XML Schema", "Data Package", "CMake C++"):
            with self.subTest(layout=layout):
                result = run_in_layout(self, layout, schema_compatibility, ci("xmllint --noout data/catalog.xml"))
                self.assertEqual(result.status, Status.SKIP)
