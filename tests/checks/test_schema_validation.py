"""The schema-validation check: CI validates each format's documents against their schemas."""

from __future__ import annotations

import unittest

from project_validator.checks.schema_validation import own_check, schema_validation
from project_validator.core import Result, Status
from project_validator.facts.schema import SCHEMA
from tests.support import github_job, run_in_layout

_DEPENDABOT = {".github/dependabot.yml": "version: 2\nupdates: []\n"}
_VALIDATED = "check-jsonschema --schemafile schema/catalog.schema.json data/catalog.json"


class SchemaValidationTests(unittest.TestCase):
    def test_applies_to_the_formats_with_a_validator(self) -> None:
        self.assertEqual(schema_validation.aspect, SCHEMA)
        # Every project, for its files with a published schema; the formats' own part judges these.
        self.assertEqual(schema_validation.languages, frozenset())
        self.assertLessEqual({"JSON Schema", "Kubernetes"}, own_check().languages)

    def test_a_validator_run_passes_and_none_fails(self) -> None:
        validated = github_job("ubuntu-latest", _VALIDATED)
        self.assertEqual(
            run_in_layout(self, "JSON Schema", schema_validation, validated),
            Result.passed("CI validates the documents against their schemas with check-jsonschema"),
        )
        result = run_in_layout(
            self, "JSON Schema", schema_validation, github_job("ubuntu-latest", "prettier --check .")
        )
        self.assertEqual((result.status, result.message), (Status.FAIL, "no schema validation found in what CI runs"))
        self.assertTrue(result.details[0].startswith("consider running in CI: "))
        kubernetes = github_job("ubuntu-latest", "helm template charts/shop | kubeconform -strict")
        self.assertEqual(
            run_in_layout(self, "Kubernetes manifests", schema_validation, kubernetes),
            Result.passed("CI validates the documents against their schemas with kubeconform"),
        )

    def test_a_project_s_own_formats_and_published_schemas_are_two_places_and_the_worst_is_its_status(self) -> None:
        published = "check-jsonschema --builtin-schema vendor.dependabot .github/dependabot.yml"
        for layout, line, places in (
            ("JSON Schema", _VALIDATED, [("JSON Schema", Status.PASS), ("Published schemas", Status.FAIL)]),
            ("Kubernetes manifests", published, [("Kubernetes", Status.FAIL), ("Published schemas", Status.PASS)]),
        ):
            files = {**_DEPENDABOT, **github_job("ubuntu-latest", line)}
            result = run_in_layout(self, layout, schema_validation, files)
            self.assertEqual(result.status, Status.FAIL)
            self.assertIn("; Published schemas: ", result.message)
            self.assertEqual([(place.ecosystem, place.result.status) for place in result.places], places)

    def test_with_published_schemas_alone_their_result_is_the_check_s(self) -> None:
        result = run_in_layout(self, "CMake C++", schema_validation, _DEPENDABOT)
        self.assertEqual(
            (result.status, result.message, [place.ecosystem for place in result.places]),
            (Status.FAIL, "1 file with a published schema is not validated in CI", ["Published schemas"]),
        )

    def test_a_project_with_nothing_to_validate_is_not_asked(self) -> None:
        result = run_in_layout(self, "CMake C++", schema_validation, github_job("ubuntu-latest", "cmake --build build"))
        self.assertEqual(result.status, Status.SKIP)
