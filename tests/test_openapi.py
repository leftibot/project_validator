"""The OpenAPI/AsyncAPI profile: formats recognised by their top-level key, and the linters that validate them."""

from __future__ import annotations

import unittest

from project_validator.checks.schema_validation import schema_validation
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Result, Status
from project_validator.ecosystems.openapi import API_ECOSYSTEM
from tests.layouts.openapi import ASYNCAPI, OPENAPI
from tests.support import LayoutTestCase, ci, github_action, make_context, temp_project, uses

LAYOUT = "OpenAPI description"
RULESET = {".spectral.yaml": "extends: spectral:oas\n"}
VALIDATED = "CI validates the documents against their schemas with {}"


class RecognitionTests(unittest.TestCase):
    def test_descriptions_are_told_by_their_top_level_key(self) -> None:
        cases = (
            ({"openapi.yaml": OPENAPI}, {"OpenAPI"}),
            ({"api/shop.json": '{\n  "openapi": "3.0.3",\n  "info": {}\n}\n'}, {"OpenAPI"}),
            ({"swagger.yml": "swagger: '2.0'\ninfo:\n  title: Shop\n"}, {"OpenAPI"}),
            ({"events.yaml": ASYNCAPI}, {"AsyncAPI"}),
            ({"openapi.yaml": OPENAPI, "events.yaml": ASYNCAPI}, {"OpenAPI", "AsyncAPI"}),
        )
        for files, formats in cases:
            with self.subTest(files=files), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertEqual(structure.languages, frozenset())
                self.assertEqual(structure.formats & API_ECOSYSTEM.languages, frozenset(formats))
                self.assertEqual(structure.recognised_by["OpenAPI/AsyncAPI"], ("content",))
        # A key that is not at the top level, or a workflow, is no description.
        for files in ({"config.yaml": "tools:\n  openapi: 3.1.0\n"}, {".github/workflows/ci.yml": "on: push\n"}):
            with self.subTest(files=files), temp_project(files) as root:
                self.assertFalse(make_context(root).structure.formats & API_ECOSYSTEM.languages)
        self.assertEqual((API_ECOSYSTEM.kind, API_ECOSYSTEM.toolchain), ("format", None))

    def test_ci_usage(self) -> None:
        for text in (
            "spectral lint openapi.yaml",
            "redocly lint openapi.yaml",
            "uses: stoplightio/spectral-action@v0.8",
        ):
            with self.subTest(text=text):
                self.assertTrue(uses(API_ECOSYSTEM, text))
        self.assertFalse(uses(API_ECOSYSTEM, "npm test"))


class OpenApiTests(LayoutTestCase, layout=LAYOUT):
    def test_the_linters_validate_and_analyse(self) -> None:
        for files, tool in (
            ({**RULESET, **ci("spectral lint openapi.yaml")}, "spectral"),
            ({**RULESET, **ci("npx @stoplight/spectral-cli lint openapi.yaml")}, "spectral"),
            ({**RULESET, **github_action("stoplightio/spectral-action@v0.8", file_glob="openapi.yaml")}, "spectral"),
            (ci("redocly lint openapi.yaml"), "redocly"),
            (ci("vacuum lint openapi.yaml"), "vacuum"),
            (ci("swagger-cli validate openapi.yaml"), "swagger-cli"),
            (ci("openapi-generator-cli validate -i openapi.yaml"), "openapi-generator"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(schema_validation, files), Result.passed(VALIDATED.format(tool)))
                self.assertEqual(self._run(static_analysis, files).status, Status.PASS)
        # spectral does nothing without a ruleset; the AsyncAPI CLI reads AsyncAPI, not OpenAPI.
        self.assertEqual(self._run(static_analysis, ci("spectral lint openapi.yaml")).status, Status.WARN)
        self.assertEqual(self._run(schema_validation, ci("asyncapi validate events.yaml")).status, Status.FAIL)
        self.assertEqual(self._run(schema_validation, ci("redocly bundle openapi.yaml")).status, Status.FAIL)

    def test_asyncapi_descriptions_are_validated_by_the_asyncapi_cli_or_spectral(self) -> None:
        for files in (
            {"events.yaml": ASYNCAPI, **ci("asyncapi validate events.yaml")},
            {"events.yaml": ASYNCAPI, **RULESET, **ci("spectral lint events.yaml")},
        ):
            with self.subTest(files=files), temp_project(files) as root:
                result = schema_validation.run(make_context(root))
                self.assertEqual(result.status, Status.PASS)
        with temp_project({"events.yaml": ASYNCAPI, **ci("redocly lint events.yaml")}) as root:
            self.assertEqual(schema_validation.run(make_context(root)).status, Status.FAIL)


class DescriptionTests(unittest.TestCase):
    """What a description declares, read at test time (its readers are made at import, #913)."""

    def test_the_specification_and_info_version(self) -> None:
        from project_validator.ecosystems.openapi import _read_description

        read = _read_description("openapi", "swagger")
        swagger = read('swagger: "2.0"\ninfo:\n  version: 1.2.3\n')
        self.assertEqual(
            (swagger.declared, swagger.missing, swagger.outdated) if swagger else None,
            ({"swagger": "2.0", "info.version": "1.2.3"}, (), "Swagger 2.0 is superseded by OpenAPI 3.0"),
        )
        openapi = read("openapi: 3.1.0\ninfo: 5\n")
        self.assertEqual(
            (openapi.declared, openapi.missing, openapi.outdated) if openapi else None,
            ({"openapi": "3.1.0"}, ("info.version",), None),
        )
        neither = read("info:\n  title: x\n")
        self.assertEqual(neither.missing if neither else None, ("openapi", "info.version"))
        self.assertEqual([read("[1, 2]\n"), read("{bad")], [None, None])
