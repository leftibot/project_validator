"""The JSON Schema profile: a format recognised by intent, its validators and formatters."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.schema_compatibility import schema_compatibility
from emptyproof.checks.schema_validation import schema_validation
from emptyproof.core import Result, Status
from emptyproof.ecosystems.json_schema import JSON_SCHEMA_ECOSYSTEM
from tests.layouts.json_schema import CATALOG, SCHEMA
from tests.support import (
    GITHUB_WORKFLOW,
    LayoutTestCase,
    ci,
    make_context,
    temp_project,
    uses,
)

LAYOUT = "JSON Schema"
DIALECT_ONLY = '{\n  "$schema": "https://json-schema.org/draft/2020-12/schema",\n  "type": "object"\n}\n'
INSTANCE_OF_ANOTHER = '{\n  "$schema": "https://json.schemastore.org/tsconfig",\n  "compilerOptions": {}\n}\n'
NESTED = {
    "report.json": '{\n  "facts": [\n    {\n      "$schema": "https://json-schema.org/draft/2020-12/schema"\n'
    "    }\n  ]\n}\n"
}


BASE = '"$RUNNER_TEMP/base.json"'
DIFF = f'json-schema-diff {BASE} schema/catalog.schema.json > "$RUNNER_TEMP/diff.jsonl"'
# This repository's own CI lines (.github/workflows/ci.yml, the schemas job).
RUST_INSTALL = "cargo install json-schema-diff --version 0.1.8 --locked --features build-binary"
RUST_DIFF = """git fetch --depth=1 origin "${GITHUB_BASE_REF:-main}"
for schema in schema/*.schema.json; do
  git show "FETCH_HEAD:$schema" > "$RUNNER_TEMP/base.json" 2>/dev/null || continue
  json-schema-diff "$RUNNER_TEMP/base.json" "$schema" > "$RUNNER_TEMP/diff.jsonl"
  if grep '"is_breaking":true' "$RUNNER_TEMP/diff.jsonl"; then exit 1; fi
done
"""


class RecognitionTests(unittest.TestCase):
    def test_schemas_are_told_by_name_or_by_dialect_never_by_plain_json(self) -> None:
        for files in ({"schema/catalog.schema.json": SCHEMA}, {"schemas/shop.json": DIALECT_ONLY}):
            with self.subTest(files=files), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertEqual(
                    (structure.languages, structure.formats), (frozenset(), frozenset({"JSON", "JSON Schema"}))
                )
                self.assertEqual(structure.recognised_by["JSON Schema"], ("content",))
        # A schema quoted inside another document (a report of this validator's facts) is no schema.
        for files in ({"data/catalog.json": CATALOG}, {"tsconfig.json": INSTANCE_OF_ANOTHER}, NESTED):
            with self.subTest(files=files), temp_project(files) as root:
                self.assertEqual(make_context(root).structure.formats, frozenset({"JSON"}))
        self.assertEqual((JSON_SCHEMA_ECOSYSTEM.kind, JSON_SCHEMA_ECOSYSTEM.toolchain), ("format", None))

    def test_ci_usage(self) -> None:
        for text in (
            "check-jsonschema --schemafile s.json d.json",
            "ajv validate -s s.json -d d.json",
            "jv s.json d.json",
        ):
            with self.subTest(text=text):
                self.assertTrue(uses(JSON_SCHEMA_ECOSYSTEM, text))
        self.assertFalse(uses(JSON_SCHEMA_ECOSYSTEM, "npm test"))


class JsonSchemaTests(LayoutTestCase, layout=LAYOUT):
    def test_the_validators_validate_the_documents(self) -> None:
        for line, tool in (
            ("check-jsonschema --schemafile schema/catalog.schema.json data/catalog.json", "check-jsonschema"),
            ("pipx run check-jsonschema --schemafile schema/catalog.schema.json data/*.json", "check-jsonschema"),
            ("npx ajv-cli validate -s schema/catalog.schema.json -d data/catalog.json", "ajv"),
            ("ajv test -s schema/catalog.schema.json -d data/catalog.json --valid", "ajv"),
            ("jsonschema -i data/catalog.json schema/catalog.schema.json", "jsonschema"),
            ("jv schema/catalog.schema.json data/catalog.json", "jv"),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self._run(schema_validation, ci(line)),
                    Result.passed(f"CI validates the documents against their schemas with {tool}"),
                )
        # Compiling a schema checks the schema, not the documents.
        result = self._run(schema_validation, ci("ajv compile -s schema/catalog.schema.json"))
        self.assertEqual((result.status, result.message), (Status.FAIL, "no schema validation found in what CI runs"))
        self.assertIn("consider running in CI:", result.details[0])

    def test_prettier_and_biome_format_the_schemas(self) -> None:
        for line in ("prettier --check .", "npx prettier -l schema", "biome format .", "biome ci .", "biome check ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.PASS)
        configured = {".prettierrc": '{ "printWidth": 100 }\n', **ci("prettier --check .")}
        self.assertEqual(self._run(code_formatting, configured).message, ".prettierrc is defined and CI runs prettier")
        for line in ("prettier --write .", "biome format --write .", "biome check --fix ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)

    def test_json_schema_diff_checks_the_schemas_for_breaking_changes(self) -> None:
        """Sentry's json-schema-diff (the Rust crate, which reads Draft 2020-12) as this repository's CI runs it: fails
        on a breaking change from the base branch's schema that the format's version does not own up to."""
        self.assertEqual(
            self._run(schema_compatibility, ci(RUST_INSTALL, RUST_DIFF)),
            Result.passed("CI checks the schemas for breaking changes with json-schema-diff (Rust)"),
        )
        self.assertEqual(self._run(schema_compatibility, ci(RUST_INSTALL)).status, Status.FAIL)

    def test_the_rust_crate_is_told_by_how_the_job_installs_it(self) -> None:
        """cargo install, cargo binstall or a Rust tool-installing action bring Sentry's crate, which reads the
        layout's Draft 2020-12 schema."""
        action = {
            GITHUB_WORKFLOW: json.dumps(
                {
                    "jobs": {
                        "schemas": {
                            "runs-on": "ubuntu-latest",
                            "steps": [
                                {"uses": "taiki-e/install-action@v2", "with": {"tool": "json-schema-diff"}},
                                {"run": DIFF},
                            ],
                        }
                    }
                }
            )
        }
        for files in (
            ci(RUST_INSTALL, DIFF),
            ci("cargo binstall --no-confirm json-schema-diff@0.1.8", DIFF),
            ci("cargo-binstall -y json-schema-diff", DIFF),
            action,
        ):
            with self.subTest(files=files):
                result = self._run(schema_compatibility, files)
                self.assertEqual(
                    result.message, "CI checks the schemas for breaking changes with json-schema-diff (Rust)"
                )

    def test_the_npm_package_earns_nothing_on_draft_2020_12_schemas(self) -> None:
        """The npm json-schema-diff reads draft-07 and before, so it checks nothing on a Draft 2020-12 schema. npx,
        npm, package.json, or no install step at all bring it."""
        package = {"package.json": json.dumps({"devDependencies": {"json-schema-diff": "1.0.0"}})}
        for files in (
            ci(f"npx json-schema-diff {BASE} schema/catalog.schema.json"),
            ci("npm install -g json-schema-diff", DIFF),
            {**package, **ci(DIFF)},
            ci(DIFF),
            ci(RUST_INSTALL, f"npx json-schema-diff {BASE} schema/catalog.schema.json"),
        ):
            with self.subTest(files=files):
                result = self._run(schema_compatibility, files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("the npm json-schema-diff cannot read Draft 2020-12", "\n".join(result.details))
        # On a draft-07 schema, the npm package is the tool it was.
        draft_07 = {"schema/catalog.schema.json": SCHEMA.replace("2020-12/schema", "draft-07/schema#")}
        result = self._run(schema_compatibility, {**draft_07, **ci(f"npx json-schema-diff {BASE} x.schema.json")})
        self.assertEqual(result, Result.passed("CI checks the schemas for breaking changes with json-schema-diff"))
