"""Expected failures for data-format bugs (upstream #232, #233, #271, #272, #273).

Each test asserts the correct behaviour; when the bug is fixed it passes unexpectedly and its decorator goes.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.data_wellformed import data_wellformed
from project_validator.checks.link_check import link_check
from project_validator.checks.schema_declared import schema_declared
from project_validator.checks.schema_examples import schema_examples
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.type_checking import type_checking
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.openapi import API_FORMATS
from project_validator.runner import run_check
from tests.layouts.openapi import ASYNCAPI, OPENAPI
from tests.support import github_job, make_context, temp_project

# A CI job parsing the JSON and YAML files.
PARSED = github_job("ubuntu-latest", "check-json .", "check-yaml .")
# JSON files whose tools accept `//` comments and trailing commas.
JSONC_BY_CONVENTION = {
    "pyrightconfig.json": '{\n  "disableBytesTypePromotions": false, // TODO: change once 3.12 is the minimum\n}\n',
    "turbo.json": '{"tasks": {"build": {// Run `build` in workspaces I depend on first\n"outputs": []}}}\n',
    ".luarc.json": '{"runtime.version": "LuaJIT",}\n',
    "version.json": '{"version": "1.0", // we release out of main\n "publicReleaseRefSpec": []}\n',
    "asv_benchmarks/asv.conf.json": '{\n    // The version of the config file format.\n    "version": 1\n}\n',
}
# drift's build.yaml: `:target` names in a flow sequence, valid YAML 1.2.
FLOW_COLON_SCALARS = {"build.yaml": "targets:\n  $default:\n    dependencies: [:drift_regular, :web_worker]\n"}
# junit5's antora-playbook.yml: a template; Gradle substitutes its `@TOKEN@` placeholders.
TEMPLATE_PLACEHOLDERS = {
    "documentation/antora-playbook.yml": "content:\n  sources:\n  - url: @GIT_REPO_ROOT@\n    branches: @GIT_BRANCH@\n"
}

# JSON Schemas *about* API descriptions (SchemaStore): the key is a property name inside `properties`, not a version.
_SCHEMA_ABOUT = '{{\n  "$schema": "{}",\n  "properties": {{\n    "{}": {{"type": "string"}}\n  }}\n}}\n'
OPENAPI_SCHEMA = _SCHEMA_ABOUT.format("https://json-schema.org/draft/2020-12/schema", "openapi")
ASYNCAPI_SCHEMA = _SCHEMA_ABOUT.format("http://json-schema.org/draft-04/schema#", "asyncapi")
# Redocly's configuration: its top-level `openapi:` is a theme section (openapi-starter).
REDOCLY_PROJECT = {
    "redocly.yaml": "apis:\n  sample@v1:\n    root: openapi.yaml\nopenapi:\n  codeSamples: {}\n",
    "openapi.yaml": OPENAPI,
}
DECLARED_OPENAPI = Result.passed("1 OpenAPI file declares its version (openapi) and info.version")

# asyncapi/spec: the CLI validates every document under examples/.
ASYNCAPI_EXAMPLES = {"examples/a.yaml": ASYNCAPI, **github_job("ubuntu-latest", "asyncapi validate examples/a.yaml")}
# OAI/OpenAPI-Specification: `yarn test` runs a program from a git dependency.
_OAI_DEPENDENCIES = {"@oai/build-infra": "git+https://github.com/OAI/build-infra.git#main"}
_OAI_PACKAGE = {"main": "index.js", "scripts": {"test": "oai-spec-test"}, "devDependencies": _OAI_DEPENDENCIES}
UNKNOWN_TEST_PROGRAM = {
    "package.json": json.dumps(_OAI_PACKAGE),
    "index.js": "",
    "a.test.js": "",
    **github_job("ubuntu-latest", "yarn test"),
}
# SchemaStore: src/schemas/json/tsconfig.json is the *schema* for tsconfig files.
TSCONFIG_SCHEMA = (
    '{\n  "$schema": "http://json-schema.org/draft-07/schema#",\n'
    '  "$id": "https://json.schemastore.org/tsconfig.json",\n  "type": "object"\n}\n'
)
SCHEMA_STORE = {
    "index.js": "",
    "package.json": json.dumps({"main": "index.js"}),
    "jsconfig.json": '{"compilerOptions": {"strict": true, "checkJs": true}}\n',
    "schemas/tsconfig.json": TSCONFIG_SCHEMA,
    "src/types.ts": "",
    **github_job("ubuntu-latest", "npx tsc --project jsconfig.json"),
}
STRICT_JSCONFIG = Result.passed("tsc (jsconfig.json) runs; strict mode bonus: tsc (jsconfig.json)")

# protovalidate: separate buf modules whose buf.yaml turns PACKAGE_DEFINED off.
BUF_WITHOUT_PACKAGE_RULE = "version: v2\nlint:\n  use:\n    - STANDARD\n  except:\n    - PACKAGE_DEFINED\n"
UNPACKAGED_PROTO = 'syntax = "proto3";\n\nmessage Example {\n  int32 value = 1;\n}\n'
# opentelemetry-proto: Markdown docs that CI link-checks with lychee.
MARKDOWN_DOCS_WITH_LYCHEE = {
    "docs/specification.md": "# Specification\n\nSee [the README](../README.md).\n",
    "README.md": "# OpenTelemetry Protocol\n",
    ".lychee.toml": "include_fragments = true\n",
    **github_job("ubuntu-latest", "lychee --config .lychee.toml --root-dir . ."),
}


def _run(selected: Check, files: Mapping[str, str]) -> Result:
    with temp_project(files) as root:
        return run_check(selected, make_context(root))


def _api_formats(files: Mapping[str, str]) -> frozenset[str]:
    """The API description formats `files` is recognised as."""
    with temp_project(files) as root:
        return make_context(root).structure.formats & API_FORMATS


def _module_at(directory: str) -> dict[str, str]:
    """A buf module at `directory` that does not require a package, with a packageless schema."""
    return {f"{directory}/buf.yaml": BUF_WITHOUT_PACKAGE_RULE, f"{directory}/example.proto": UNPACKAGED_PROTO}


class DataWellformedTests(unittest.TestCase):
    def test_json_files_that_are_jsonc_by_their_tools_specification_parse(self) -> None:
        """JSON whose tool accepts `//` comments and trailing commas parses (llama.cpp, koreader and others)."""
        for path, text in JSONC_BY_CONVENTION.items():
            with self.subTest(path=path):
                result = _run(data_wellformed, {path: text, **PARSED})
                self.assertEqual(result.status, Status.PASS, result.details)

    def test_yaml_flow_scalars_may_start_with_a_colon_and_templates_are_not_judged(self) -> None:
        """A `:`-scalar in `[...]` is valid YAML 1.2 (drift); a `@TOKEN@` template is not failed (junit5)."""
        with self.subTest(files="flow scalars"):
            result = _run(data_wellformed, {**FLOW_COLON_SCALARS, **PARSED})
            self.assertEqual(result.status, Status.PASS, result.details)
        with self.subTest(files="template"):
            result = _run(data_wellformed, TEMPLATE_PLACEHOLDERS)
            self.assertNotEqual(result.status, Status.FAIL, result.details)


class ApiDescriptionTests(unittest.TestCase):
    def test_schemas_about_descriptions_and_the_redocly_configuration_are_not_descriptions(self) -> None:
        """A JSON Schema of API descriptions (SchemaStore) and a `redocly.yaml` (openapi-starter) are not ones."""
        for path, text in (("openapi-3.X.json", OPENAPI_SCHEMA), ("definitions/asyncapi.json", ASYNCAPI_SCHEMA)):
            with self.subTest(path=path):
                self.assertEqual(_api_formats({path: text}), frozenset())
        with self.subTest(path="redocly.yaml"):
            self.assertEqual(_run(schema_declared, REDOCLY_PROJECT), DECLARED_OPENAPI)


class JsonSchemaAndOpenApiGapTests(unittest.TestCase):
    def test_the_asyncapi_cli_run_over_examples_checks_them(self) -> None:
        """The AsyncAPI CLI run over `examples/` checks the schemas' examples (asyncapi/spec)."""
        self.assertEqual(_run(schema_examples, ASYNCAPI_EXAMPLES).status, Status.PASS)

    def test_a_test_program_from_a_git_dependency_is_unknown(self) -> None:
        """A `test` script running a git dependency's program is unknown, for the package's languages only.

        Regression: OAI/OpenAPI-Specification (upstream #273).
        """
        result = _run(tests_run, UNKNOWN_TEST_PROGRAM)
        self.assertEqual(result.status, Status.UNKNOWN, result)
        self.assertIn("oai-spec-test", " ".join(result.details))
        # Python has no tests, whatever the JavaScript program runs.
        mixed = _run(static_analysis, {**UNKNOWN_TEST_PROGRAM, "tools/build.py": "print(1)\n", "pyproject.toml": ""})
        [python] = (place for place in mixed.places if place.ecosystem == "Python")
        self.assertEqual(python.result.status, Status.FAIL, python.result)
        # A program of a registry dependency, or with no git dependency, is known.
        for package in (
            {
                **_OAI_PACKAGE,
                "scripts": {"test": "build-infra-test"},
                "devDependencies": {**_OAI_DEPENDENCIES, "build-infra-test": "^1"},
            },
            {**_OAI_PACKAGE, "devDependencies": {}},
        ):
            with self.subTest(package=package):
                files = {**UNKNOWN_TEST_PROGRAM, "package.json": json.dumps(package)}
                self.assertEqual(_run(tests_run, files).status, Status.FAIL)

    def test_a_schema_named_like_a_configuration_is_not_one(self) -> None:
        """A JSON Schema called tsconfig.json is not a TypeScript configuration (SchemaStore)."""
        # TypeScript beside the schemas' JavaScript: the result names its language (#738).
        found = _run(type_checking, SCHEMA_STORE)
        self.assertEqual((found.status, found.message), (Status.PASS, f"TypeScript: {STRICT_JSCONFIG.message}"))


class ProtobufTests(unittest.TestCase):
    def test_a_module_without_the_package_rule_is_not_failed_for_its_missing_package(self) -> None:
        """A `.proto` file needs no package where `buf.yaml` excepts `PACKAGE_DEFINED` (protovalidate)."""
        for directory in ("examples", "e2e/bzlmod"):
            with self.subTest(module=directory):
                result = _run(schema_declared, _module_at(directory))
                self.assertNotEqual(result.status, Status.FAIL, result.details)

    def test_markdown_docs_with_a_link_checker_are_judged(self) -> None:
        """Plain Markdown docs are judged like a documentation site (opentelemetry-proto, upstream #271)."""
        result = _run(link_check, MARKDOWN_DOCS_WITH_LYCHEE)
        self.assertEqual(result.status, Status.PASS, result)
        linted = _run(static_analysis, MARKDOWN_DOCS_WITH_LYCHEE)
        self.assertEqual(linted.status, Status.FAIL, linted)
        self.assertIn("markdownlint", " ".join(linted.details))
        unchecked = _run(link_check, {**MARKDOWN_DOCS_WITH_LYCHEE, **github_job("ubuntu-latest", "make")})
        self.assertNotEqual(unchecked.status, Status.PASS, unchecked)

    def test_documentation_in_subdirectories_only_is_found(self) -> None:
        with temp_project({"doc/guide/install.markdown": "# Install\n", "doc/api/z.markdown": "# Z\n"}) as root:
            self.assertIn("Markdown documentation", make_context(root).structure.formats)

    def test_markdown_alone_or_a_generators_site_is_no_markdown_documentation(self) -> None:
        """A README alone is no documentation; a generated docs/ is the generator's site."""
        for files in (
            {"README.md": "# Project\n", "CONTRIBUTING.md": "# Contributing\n"},
            {"docs/index.md": "# Docs\n", "mkdocs.yml": "site_name: x\n"},
            {"docs/index.md": "# Docs\n", "docs/conf.py": "project = 'x'\nextensions = []\n"},
            {"docs/index.rst": "Docs\n====\n"},
        ):
            with self.subTest(files=sorted(files)), temp_project(files) as root:
                formats = make_context(root).structure.formats
            self.assertNotIn("Markdown documentation", formats)
