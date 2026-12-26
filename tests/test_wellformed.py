"""Data-file facts: each file in a format with a parser, parsed once at extraction."""

from __future__ import annotations

import types
import unittest
from collections.abc import Mapping
from unittest import mock

from project_validator.checks.data_wellformed import data_wellformed
from project_validator.components import add_plugin_modules
from project_validator.core import Project, Status
from project_validator.ecosystems import isolated_registry, register
from project_validator.facts import Origin
from project_validator.facts.wellformed import DataFile, ParseError, Parser, data_file_facts, parsed_formats
from project_validator.runner import run_check
from tests.support import FORMAT_ECOSYSTEM, make_context, temp_project


def _parse(_path: str, data: bytes) -> None:
    if data == b"bad":
        raise ParseError("bad data", 2, 3)
    if data == b"where?":
        raise ParseError("somewhere")
    if data == b"deep":
        raise RecursionError


PARSER = Parser(format="WDATA", parse=_parse)


def _data_files(files: Mapping[str, str]) -> dict[str, DataFile]:
    with isolated_registry(), temp_project(files) as root:
        register(FORMAT_ECOSYSTEM)
        context = make_context(root)
        return {found.path: found for found in data_file_facts(context.project, context.facts, (PARSER,))}


class DataFileTests(unittest.TestCase):
    def test_each_of_the_projects_own_files_in_a_format_with_a_parser_is_parsed(self) -> None:
        files = {"a.wdata": "good", "b.wdata": "bad", "tests/c.wdata": "bad", "vendor/d.wdata": "bad", "e.wdg": "bad"}
        found = _data_files(files)
        self.assertEqual(set(found), {"a.wdata", "b.wdata", "tests/c.wdata"})
        self.assertEqual(found["a.wdata"], DataFile(origin=Origin(path="a.wdata"), format="WDATA"))
        self.assertEqual(
            found["b.wdata"],
            DataFile(origin=Origin(path="b.wdata"), format="WDATA", problem="bad data", line=2, column=3),
        )
        self.assertEqual((found["tests/c.wdata"].role, found["tests/c.wdata"].problem), ("test", "bad data"))

    def test_a_problem_may_have_no_position_and_a_file_may_be_nested_too_deeply(self) -> None:
        found = _data_files({"a.wdata": "where?", "b.wdata": "deep"})
        self.assertEqual(
            (found["a.wdata"].problem, found["a.wdata"].line, found["a.wdata"].column), ("somewhere", None, None)
        )
        self.assertEqual(found["b.wdata"].problem, "nested too deeply to read")

    def test_a_file_too_large_to_parse_is_recorded_as_unread(self) -> None:
        with mock.patch.object(Project, "size", return_value=5 * 1024 * 1024 + 1):
            [found] = _data_files({"a.wdata": "bad"}).values()
        self.assertEqual((found.problem, found.unread), (None, "larger than 5 MiB"))

    def test_the_data_files_are_facts_parsed_by_the_known_parsers(self) -> None:
        plugin = types.ModuleType("wdata_plugin")
        plugin.PARSER = PARSER  # type: ignore[attr-defined]  # a module made at run time declares no PARSER
        with isolated_registry(), temp_project({"a.wdata": "bad"}) as root:
            register(FORMAT_ECOSYSTEM)
            add_plugin_modules([plugin])
            self.assertIn("WDATA", parsed_formats())
            [found] = make_context(root).facts.of(DataFile)
        self.assertEqual((found.path, found.problem), ("a.wdata", "bad data"))
        self.assertNotIn("WDATA", parsed_formats())


# A jq template the Dockerfiles are generated from (redis/docker-library-redis).
REDIS_DOCKERFILE_TEMPLATE = (
    '{{ if env.variant == "alpine" then ( -}}\nFROM alpine:{{ .alpine.version }}\n{{ ) else ( -}}\n'
    "FROM debian:{{ .debian.version }}-slim\n{{ ) end -}}\n"
)
# A Jinja2 template Ansible renders (trailofbits/algo).
ALGO_CLOUD_INIT = (
    "#cloud-config\npackage_update: true\npackages:\n  - sudo\n"
    "{% if performance_preinstall_packages | default(false) %}\n  - git\n{% endif %}\n"
)


def _real_data_files(files: Mapping[str, str]) -> dict[str, DataFile]:
    with temp_project(files) as root:
        return {found.path: found for found in make_context(root).facts.of(DataFile)}


class TemplateTests(unittest.TestCase):
    """A file that does not parse is a template, not malformed, when its name or a line-opening block says so (#473)."""

    def test_a_file_whose_name_says_template_is_not_malformed(self) -> None:
        found = _real_data_files({"Dockerfile.template": REDIS_DOCKERFILE_TEMPLATE, "config.tmpl.yaml": "a: [\n"})
        self.assertEqual(
            {path: (data.problem, data.unread) for path, data in found.items()},
            {
                "Dockerfile.template": (None, "a template (its name says so), rendered before it is read"),
                "config.tmpl.yaml": (None, "a template (its name says so), rendered before it is read"),
            },
        )

    def test_a_file_a_template_block_opens_a_line_of_is_not_malformed(self) -> None:
        indented = "steps:\n  {%- for step in steps %}\n  - run: {{ step }}\n  {%- endfor %}\n"
        found = _real_data_files({"files/cloud-init/base.yml": ALGO_CLOUD_INIT, "ci.yml": indented})
        expected = "a template (a line opens a template block, `{%`), rendered before it is read"
        self.assertEqual(found["files/cloud-init/base.yml"].unread, expected)
        self.assertEqual((found["ci.yml"].problem, found["ci.yml"].unread), (None, expected))

    def test_a_format_whose_only_files_are_templates_passes_unparsed(self) -> None:
        with temp_project({"config.tmpl.yaml": "a: [\n", "a.py": ""}) as root:
            result = run_check(data_wellformed, make_context(root))
        self.assertEqual((result.status, result.message), (Status.PASS, "1 YAML file not parsed"))

    def test_a_template_that_parses_is_parsed_and_broken_data_is_still_broken(self) -> None:
        """CloudFormation's `*.template.json` is data that parses; a `{{` inside a line opens no block."""
        files = {
            "stack.template.json": '{"Resources": {}}\n',
            "broken.yaml": "a: [\nb: x {{ y }}\n",
            "Dockerfile": "FROM alpine\nNOPE {{ x }}\n",
        }
        found = _real_data_files(files)
        self.assertEqual((found["stack.template.json"].problem, found["stack.template.json"].unread), (None, None))
        for path in ("broken.yaml", "Dockerfile"):
            with self.subTest(path=path):
                self.assertIsNotNone(found[path].problem)
                self.assertIsNone(found[path].unread)
