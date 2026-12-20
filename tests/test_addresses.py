"""How the outputs address what they show (upstream #550): ids for checks, places, steps, languages; detail lines."""

from __future__ import annotations

import dataclasses
import json
import re
import unittest
from typing import Any, ClassVar

from project_validator.addresses import (
    check_id,
    key,
    language_id,
    place_id,
    step_id,
)
from project_validator.analysis import Analysis, Git, analyse
from project_validator.ecosystems import registered
from project_validator.plugins import discover
from project_validator.views import html
from project_validator.views.common import judged_places
from tests.support import make_context, temp_project
from tests.test_cli import run_cli


class KeyTests(unittest.TestCase):
    def test_a_name_reads_as_it_is_said(self) -> None:
        self.assertEqual(
            [
                key(name)
                for name in ("C++", "C#", "F#", ".NET", "Objective-C", "OpenAPI/AsyncAPI", "Documentation site")
            ],
            ["cpp", "csharp", "fsharp", "dotnet", "objective-c", "openapi-asyncapi", "documentation-site"],
        )

    def test_a_directory_s_separators_become_single_dashes(self) -> None:
        self.assertEqual(key("packages/@scope/core"), "packages-scope-core")
        self.assertEqual(key("a--b/"), "a-b")

    def test_every_language_format_and_ecosystem_has_a_key_of_its_own(self) -> None:
        names = {name for ecosystem in registered() for name in (ecosystem.label, *ecosystem.languages)}
        keys = {key(name) for name in names}
        self.assertEqual(len(keys), len(names))
        self.assertNotIn("", keys)
        self.assertFalse([found for found in keys if "--" in found or found.startswith("-")])

    def test_every_check_name_is_its_own_key(self) -> None:
        self.assertEqual([check.name for check in discover().checks if key(check.name) != check.name], [])


class IdTests(unittest.TestCase):
    def test_a_check_is_its_name(self) -> None:
        self.assertEqual(check_id("coverage"), "check-coverage")

    def test_a_place_is_its_check_its_ecosystem_and_its_unit(self) -> None:
        self.assertEqual(place_id("coverage", "C", "."), "check-coverage--c--root")
        self.assertEqual(place_id("coverage", "C++", "libs/core"), "check-coverage--cpp--libs-core")

    def test_a_unit_s_auxiliary_code_is_a_place_of_its_own(self) -> None:
        """#934: product and auxiliary code of one ecosystem in one unit are two places."""
        self.assertEqual(place_id("lint", "JVM", ".", auxiliary=True), "check-lint--jvm--root--auxiliary")
        self.assertEqual(step_id("lint", "JVM", ".", auxiliary=True), "step-lint--jvm--root--auxiliary")

    def test_the_whole_project_leaves_its_unit_out_and_has_no_ecosystem(self) -> None:
        self.assertEqual(place_id("license", "", ""), "check-license--project")
        self.assertEqual(place_id("ci-present", "Python", ""), "check-ci-present--python")

    def test_a_next_step_is_named_like_its_place(self) -> None:
        self.assertEqual(step_id("coverage", "C#", "."), "step-coverage--csharp--root")
        self.assertEqual(step_id("license", "", ""), "step-license--project")

    def test_a_language_is_its_key(self) -> None:
        self.assertEqual([language_id(name) for name in ("C++", "C#")], ["language-cpp", "language-csharp"])


# A C++ and Python project whose CI pins an action to a tag: a detail naming the workflow, steps, two ecosystems.
PROJECT = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "",
    "scripts/release.py": "",
    ".github/workflows/ci.yml": "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n      - run: cmake -B build && cmake --build build\n",
}


class JsonIdTests(unittest.TestCase):
    """`--format json` (version 2): ids for checks, places and next steps; file and line for details; slot places."""

    output: ClassVar[dict[str, Any]]

    @classmethod
    def setUpClass(cls) -> None:
        with temp_project(PROJECT) as root:
            _, printed, _ = run_cli("--format", "json", "--score", str(root))
        cls.output = json.loads(printed)

    def test_the_format_is_version_5(self) -> None:
        self.assertEqual((self.output["format"], self.output["version"]), ("results", "10"))

    def test_each_check_and_place_has_its_id(self) -> None:
        for result in self.output["results"]:
            with self.subTest(result["check"]):
                self.assertEqual(result["id"], check_id(result["check"]))
                for place in result["places"]:
                    self.assertEqual(place["id"], place_id(result["check"], place["ecosystem"], place["unit"]))
        [coverage] = (result for result in self.output["results"] if result["check"] == "coverage")
        self.assertIn("check-coverage--cpp--root", [place["id"] for place in coverage["places"]])

    def test_a_detail_has_the_file_and_line_it_names(self) -> None:
        [pinning] = (result for result in self.output["results"] if result["check"] == "action-pinning")
        self.assertIn(
            {
                "text": ".github/workflows/ci.yml: actions/checkout@v4 (pinned to a tag)",
                "file": ".github/workflows/ci.yml",
                "line": 6,
            },
            pinning["details"],
        )
        details = [detail for result in self.output["results"] for detail in result["details"]]
        self.assertTrue(all(set(detail) == {"text", "file", "line"} for detail in details))
        self.assertIn(None, [detail["file"] for detail in details])

    def test_each_slot_names_its_place_and_each_step_has_its_id(self) -> None:
        scored = self.output["score"]
        slots = [
            *scored["cells"],
            *scored["next_steps"],
            *(lost for each in scored["losses"] for lost in each["slots"]),
        ]
        self.assertTrue(scored["next_steps"])
        for slot in slots:
            self.assertEqual(slot["place"], place_id(slot["check"], slot["ecosystem"], slot["unit"]))
        for step in scored["next_steps"]:
            self.assertEqual(step["id"], step_id(step["check"], step["ecosystem"], step["unit"]))


class HtmlIdTests(unittest.TestCase):
    """The HTML report's anchors are the same ids: a place's row, each next step's row, each language's view."""

    document: ClassVar[str]
    analysis: ClassVar[Analysis]

    @classmethod
    def setUpClass(cls) -> None:
        with temp_project(PROJECT) as root:
            cls.analysis = analyse(make_context(root), discover().checks)
        cls.document = html.render(cls.analysis)

    def _ids(self) -> list[str]:
        return re.findall(r' id="([^"]+)"', self.document)

    def test_every_id_is_unique(self) -> None:
        ids = self._ids()
        self.assertEqual([found for found in ids if ids.count(found) > 1], [])

    def test_each_judged_place_has_its_row(self) -> None:
        ids = set(self._ids())
        for report in self.analysis.reports:
            for place in judged_places(report):
                self.assertIn(place_id(report.check.name, place.ecosystem, place.unit), ids)

    def test_a_matrix_cell_points_at_its_place_s_row(self) -> None:
        matrix = self.document[self.document.index('id="matrix"') :]
        targets = re.findall(r'<td class="cell [^"]+"><a href="#([^"]+)"', matrix)
        self.assertTrue(targets)
        self.assertTrue(set(targets) <= set(self._ids()))
        self.assertIn("check-coverage--cpp--root", targets)

    def test_each_next_step_has_its_row(self) -> None:
        steps = self.analysis.score.next_steps if self.analysis.score else ()
        self.assertTrue(steps)
        self.assertTrue({step.id for step in steps} <= set(self._ids()))

    def test_a_language_s_view_is_named_by_its_key(self) -> None:
        self.assertIn('id="language-cpp"', self.document)
        self.assertIn('href="#language-cpp"', self.document)
        self.assertNotIn("language-c--", self.document)

    def test_the_title_is_the_project_s_name(self) -> None:
        self.assertIn(f"<title>{self.analysis.name} · project_validator</title>", self.document)


class DisplayNameTests(unittest.TestCase):
    def test_a_checkout_with_a_known_remote_is_named_by_its_repository(self) -> None:
        analysis = dataclasses.replace(
            _bare(),
            git=Git(commit="a" * 40, web="https://github.com/DaveGamble/cJSON"),
        )
        self.assertEqual(analysis.display_name, "DaveGamble/cJSON")
        self.assertIn("<title>DaveGamble/cJSON · project_validator</title>", html.render(analysis))
        self.assertIn("<h1>DaveGamble/cJSON</h1>", html.render(analysis))

    def test_without_a_remote_it_is_named_by_its_directory(self) -> None:
        analysis = _bare()
        self.assertEqual(analysis.display_name, analysis.name)


def _bare() -> Analysis:
    with temp_project({"main.c": ""}) as root:
        return analyse(make_context(root), discover().checks)
