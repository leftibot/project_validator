"""A detail carries the file and line its producer knows (upstream #550 L2), never one parsed from its text."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.core import Detail, Options, Result, reworded
from project_validator.facts import Origin
from project_validator.hints import _refitted
from project_validator.judging import labelled, not_enforced
from project_validator.parsing import Span
from project_validator.policy import configured_idle, unknown
from project_validator.runner import run_check
from tests.support import FIXTURES, Advised, checks_named, make_context, temp_project


class DetailTests(unittest.TestCase):
    def test_a_detail_is_its_text_with_a_file_and_line(self) -> None:
        found = Detail("a merge-conflict marker", file="src/a.c", line=3)
        self.assertEqual((found, found.file, found.line), ("a merge-conflict marker", "src/a.c", 3))
        self.assertEqual(f"- {found}", "- a merge-conflict marker")

    def test_a_plain_detail_has_neither(self) -> None:
        self.assertEqual((Detail("x").file, Detail("x").line), (None, None))
        self.assertEqual((Detail("x", line=3).file, Detail("x", line=3).line), (None, None))
        self.assertEqual(Detail("x", file="").file, None)

    def test_an_origin_gives_its_file_and_line(self) -> None:
        self.assertEqual(Detail.at("x", Origin(path="ci.yml", span=Span(12, 7))).where, "ci.yml:12")
        self.assertEqual(Detail.at("x", Origin(path="ci.yml", at=("jobs",))).where, "ci.yml")
        self.assertEqual(Detail("x").where, "")

    def test_an_origin_that_is_no_file_gives_none(self) -> None:
        for path in ("", "."):
            with self.subTest(path):
                self.assertEqual(Detail.at("x", Origin(path=path, span=Span(1))).file, None)

    def test_a_reworded_detail_keeps_its_place(self) -> None:
        said = reworded("C: x", Detail("x", file="a", line=2))
        # Reworded keeps the Detail, a str subclass, typed str.
        self.assertEqual((said, said.file, said.line), ("C: x", "a", 2))  # type: ignore[attr-defined]
        self.assertNotIsInstance(reworded("C: x", "x"), Detail)

    def test_a_file_named_alone_or_one_of_several(self) -> None:
        self.assertEqual(Detail.whole("LICENSE").as_dict(), {"text": "LICENSE", "file": "LICENSE", "line": None})
        self.assertEqual(Detail.about("a: x", ["a"]).where, "a")
        self.assertEqual(Detail.about("a, b: x", ["a", "b"]).where, "")

    def test_a_plain_text_as_a_detail(self) -> None:
        self.assertEqual(Detail.of("x").as_dict(), {"text": "x", "file": None, "line": None})
        found = Detail("x", file="a")
        self.assertIs(Detail.of(found), found)

    def test_a_result_s_details_keep_their_places(self) -> None:
        result = Result.failed("m", Detail("x", file="a", line=1)).with_details(Detail("y", file="b"))
        self.assertEqual(
            [Detail.of(found).as_dict() for found in result.details],
            [
                {"text": "x", "file": "a", "line": 1},
                {"text": "y", "file": "b", "line": None},
            ],
        )


def _places(details: tuple[str, ...]) -> list[tuple[str | None, int | None]]:
    return [(Detail.of(found).file, Detail.of(found).line) for found in details]


class CarriedTests(unittest.TestCase):
    """What rewrites a detail (a label before it, `not read:`, advice in the project's words) keeps its place."""

    FOUND = Detail("x", file="ci.yml", line=4)

    def test_a_label_keeps_it(self) -> None:
        result = labelled({"C": Result.failed("m", self.FOUND), "C++": Result.passed("n", "y")})
        self.assertEqual(result.details, ("C: x", "C++: y"))
        self.assertEqual(_places(result.details), [("ci.yml", 4), (None, None)])

    def test_what_was_not_read_keeps_it(self) -> None:
        result = unknown("m", (self.FOUND, self.FOUND, "z"))
        self.assertEqual(result.details[:2], ("not read: x", "not read: z"))
        self.assertEqual(_places(result.details)[:2], [("ci.yml", 4), (None, None)])

    def test_a_tool_s_reason_keeps_it(self) -> None:
        result = not_enforced(Result.failed("m"), Advised(tools=(("ruff", self.FOUND),), inert=(("mypy", self.FOUND),)))
        self.assertEqual(_places(result.details), [("ci.yml", 4), ("ci.yml", 4)])

    def test_advice_in_the_project_s_words_keeps_it(self) -> None:
        result = _refitted(Result.failed("m", Detail("consider x", file="a", line=1)), lambda text: text + "!")
        self.assertEqual(result.details, ("consider x!",))
        self.assertEqual(_places(result.details), [("a", 1)])


def details_of(name: str, files: Mapping[str, str], options: Options | None = None) -> dict[str, str]:
    """Each detail of check `name` on a project of `files` (its places' too), with the location it names."""
    [selected] = checks_named(name)
    with temp_project(files) as root:
        result = run_check(selected, make_context(root, options))
    found = [*result.details, *(detail for place in result.places for detail in place.result.details)]
    return {str(detail): Detail.of(detail).where for detail in found}


WORKFLOW = ".github/workflows/ci.yml"
CONFLICT = "<<<<<<< HEAD\na\n=======\nb\n>>>>>>> topic\n"
MIT = (FIXTURES / "well_configured_cpp" / "LICENSE").read_text(encoding="utf-8")
CPP = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "int main() {}\n"}


def workflow(*steps: str) -> str:
    return "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(
        f"      - {step}\n" for step in steps
    )


class WrittenWhereKnownTests(unittest.TestCase):
    """Each kind of producer gives the file and line it knows (upstream #550 L2); advice gives none."""

    def test_a_loose_pin_is_where_the_workflow_writes_it(self) -> None:
        found = details_of("action-pinning", {WORKFLOW: workflow("run: make", "uses: actions/checkout@v4")})
        self.assertEqual(found[f"{WORKFLOW}: actions/checkout@v4 (pinned to a tag)"], f"{WORKFLOW}:7")
        self.assertEqual([where for text, where in found.items() if text.startswith("pin each")], [""])

    def test_a_composite_action_s_pin_is_where_its_action_yml_writes_it(self) -> None:
        action = ".github/actions/setup/action.yml"
        files = {
            WORKFLOW: workflow("uses: ./.github/actions/setup"),
            action: "runs:\n  using: composite\n  steps:\n    - uses: actions/cache@v4\n",
        }
        self.assertEqual(
            details_of("action-pinning", files)[f"{action}: actions/cache@v4 (pinned to a tag)"], f"{action}:4"
        )

    def test_a_reusable_workflow_s_pin_is_its_job_s_uses(self) -> None:
        files = {WORKFLOW: "on: push\njobs:\n  call:\n    uses: o/r/.github/workflows/w.yml@main\n"}
        found = details_of("action-pinning", files)
        self.assertEqual(found[f"{WORKFLOW}: o/r/.github/workflows/w.yml@main (pinned to a branch)"], f"{WORKFLOW}:4")

    def test_what_was_not_read_is_where_the_fact_was_found(self) -> None:
        files = {**CPP, WORKFLOW: workflow("uses: some-org/lint-action@v1")}
        found = details_of("static-analysis", files)
        unread = [where for text, where in found.items() if "not read: the action some-org/lint-action@v1" in text]
        self.assertEqual(set(unread), {f"{WORKFLOW}:6"})
        self.assertEqual(found["pass --allow-unknown to judge only what could be read"], "")

    def test_a_ci_file_is_the_file_itself(self) -> None:
        found = details_of("ci-present", {**CPP, WORKFLOW: workflow("run: make")})
        self.assertEqual(found[WORKFLOW], WORKFLOW)

    def test_a_job_on_the_platform_matrix_is_where_its_workflow_defines_it(self) -> None:
        found = details_of("platform-matrix", {**CPP, WORKFLOW: workflow("run: make")})
        self.assertEqual(found[f"{WORKFLOW}: build: linux / gcc (runner default)"], f"{WORKFLOW}:3")
        self.assertEqual([where for text, where in found.items() if text.startswith("add to")], [""])

    def test_a_file_that_does_not_parse_is_where_its_parser_stopped(self) -> None:
        found = details_of("data-wellformed", {**CPP, "conf/app.yml": "a: 1\nb: [\n"})
        [broken] = [where for text, where in found.items() if text.startswith("conf/app.yml:")]
        self.assertEqual(broken, "conf/app.yml:3")
        self.assertEqual([where for text, where in found.items() if text.startswith("fix ")], [""])

    def test_test_data_that_does_not_parse_keeps_its_line(self) -> None:
        found = details_of("data-wellformed", {**CPP, "tests/data/bad.yml": "a: 1\nb: [\n"})
        [broken] = [where for text, where in found.items() if text.startswith("test data, not judged:")]
        self.assertEqual(broken, "tests/data/bad.yml:3")

    def test_a_large_file_is_that_file(self) -> None:
        found = details_of("large-files", {**CPP, "blob.bin": "x" * 4096}, Options(max_file_size=1024))
        self.assertEqual(found["blob.bin (4 KiB)"], "blob.bin")

    def test_a_conflict_marker_is_its_line(self) -> None:
        found = details_of("repository-hygiene", {**CPP, "src/a.cpp": f"int a;\n{CONFLICT}"})
        self.assertEqual(found["src/a.cpp:2: a merge-conflict marker"], "src/a.cpp:2")
        found = details_of("repository-hygiene", {**CPP, "tests/t.cpp": f"\n{CONFLICT}"})
        self.assertEqual(found["tests/t.cpp:2: a merge-conflict marker (test code)"], "tests/t.cpp:2")
        found = details_of("repository-hygiene", {**CPP, "src/aux.cpp": ""})
        self.assertEqual(found["src/aux.cpp: a name Windows reserves"], "src/aux.cpp")

    def test_a_license_file_named_alone_is_that_file(self) -> None:
        found = details_of("license", {**CPP, "LICENSE": MIT})
        self.assertEqual(found["LICENSE"], "LICENSE")

    def test_a_dependency_updater_s_configuration_is_that_file(self) -> None:
        dependabot = ".github/dependabot.yml"
        updates = (
            "version: 2\nupdates:\n  - package-ecosystem: github-actions\n    directory: /\n"
            "    cooldown:\n      default-days: 3\n"
        )
        files = {**CPP, WORKFLOW: workflow("uses: actions/checkout@v4"), dependabot: updates}
        self.assertEqual(details_of("dependency-updates", files)[dependabot], dependabot)

    def test_a_defunct_ci_is_its_configuration(self) -> None:
        files = {**CPP, ".travis.yml": "dist: trusty\nscript: make\n", WORKFLOW: workflow("run: make")}
        found = details_of("ci-current", files)
        self.assertEqual(
            found[".travis.yml: dist: trusty is a build environment Travis CI has discontinued"], ".travis.yml"
        )
        self.assertEqual([where for text, where in found.items() if text.startswith("remove ")], [""])

    def test_a_tool_configured_but_idle_is_its_one_configuration(self) -> None:
        files = {"lib/a.rb": "puts 1\n", ".rubocop.yml": "AllCops: {}\n", WORKFLOW: workflow("run: rake")}
        found = details_of("compiler-warnings", files)
        self.assertEqual(found["RuboCop is configured (.rubocop.yml) but does not run"], ".rubocop.yml")
        self.assertEqual(
            configured_idle("ruff", ["a.toml", "b.toml"]), "ruff is configured (a.toml, b.toml) but does not run"
        )
        self.assertEqual(Detail.of(configured_idle("ruff", ["a.toml", "b.toml"])).where, "")

    def test_a_module_that_lacks_a_pragma_is_that_module(self) -> None:
        files = {
            "lib/Shop/Cart.pm": "package Shop::Cart;\nuse strict;\n1;\n",
            WORKFLOW: workflow("run: perlcritic lib"),
        }
        found = details_of("compiler-warnings", files)
        self.assertEqual(
            found["use strict and use warnings in every module: missing in lib/Shop/Cart.pm (use warnings)"],
            "lib/Shop/Cart.pm",
        )

    def test_a_schema_that_does_not_declare_itself_is_that_schema(self) -> None:
        files = {
            "data/catalog.xml": "<catalog/>\n",
            "schema/catalog.xsd": "<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'/>\n",
        }
        found = details_of("schema-declared", files)
        self.assertEqual(found["schema/catalog.xsd: no targetNamespace"], "schema/catalog.xsd")

    def test_a_manifest_that_declares_another_license_is_that_manifest(self) -> None:
        found = details_of("license", {"pyproject.toml": "[project]\nlicense = 'Apache-2.0'\n", "LICENSE": MIT})
        self.assertEqual(found["pyproject.toml declares Apache-2.0, but the license files are MIT"], "pyproject.toml")

    def test_a_setting_that_leaves_a_tool_nothing_to_check_is_its_settings_file(self) -> None:
        files = {
            "pyproject.toml": "[project]\nname = 'a'\n",
            "src/a/__init__.py": "x = 1\n",
            ".pylintrc": "[MESSAGES CONTROL]\ndisable=all\n",
            WORKFLOW: workflow("run: pylint src"),
        }
        found = details_of("static-analysis", files)
        [inert] = [where for text, where in found.items() if text.startswith("pylint runs in CI but checks nothing")]
        self.assertEqual(inert, ".pylintrc")


if __name__ == "__main__":
    unittest.main()
