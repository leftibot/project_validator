"""Data wellformed: every data file of each format, in each unit, parses (from the `DataFile` facts)."""

from __future__ import annotations

import json
import tomllib
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import PurePosixPath
from unittest import mock

from project_validator.checks.data_wellformed import data_wellformed
from project_validator.core import Context, Options, Project, Result, Status
from project_validator.ecosystems.file_formats import FILE_FORMATS
from project_validator.named import read_named
from project_validator.plugins import discover
from project_validator.policy.wellformed import judge_wellformed
from project_validator.questions.wellformed import WellformedAnswer, wellformed_answer
from project_validator.runner import run_check
from tests.support import FIXTURES, GITHUB_WORKFLOW, github_job, github_steps, make_context, temp_project

# A project without data files has no format for the check to judge.
NOTHING_TO_JUDGE = Result.skipped("no recognised ecosystem in the project")
# A workflow that runs only on a schedule, so no step can fail a change, using a local action.
GITHUB_WORKFLOW_ON_SCHEDULE_USING_THE_ACTION = json.dumps(
    {
        "on": {"schedule": [{"cron": "0 0 * * 0"}]},
        "jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [{"uses": "./.github/actions/setup"}]}},
    }
)
# A CI job parsing every built-in format.
CHECKED = github_job("ubuntu-latest", "check-json .", "check-yaml .", "check-toml .", "check-xml .")


def _run(files: Mapping[str, str], binary: Mapping[str, bytes] | None = None, *, exclude: str = "") -> Result:
    with temp_project(files) as root:
        for path, data in (binary or {}).items():
            (root / path).write_bytes(data)
        context = make_context(root)
        if exclude:
            context.project = Project(root, frozenset({PurePosixPath(exclude)}))
        return data_wellformed.run(context)


def _raise(error: Exception) -> None:
    raise error


class DataWellformedTests(unittest.TestCase):
    def assert_fails(self, files: Mapping[str, str], *problems: str, binary: Mapping[str, bytes] | None = None) -> None:
        result = _run(files, binary)
        self.assertEqual(result.status, Status.FAIL, result.message)
        # Each format's problems, then the fix (upstream #484).
        fixes = tuple(detail for detail in result.details if detail.startswith("fix ") or ": fix " in detail)
        self.assertEqual(tuple(detail for detail in result.details if detail not in fixes), problems)
        self.assertTrue(fixes, result.details)

    def test_applies_to_the_formats_with_a_parser(self) -> None:
        built_in = {"Dockerfile", "JSON", "Jupyter", "TOML", "XML", "YAML"}
        self.assertEqual(data_wellformed.languages, frozenset(built_in | FILE_FORMATS.languages))

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = data_wellformed.run(make_context(FIXTURES / "well_configured_cpp", Options()))
        self.assertEqual(result.status, Status.PASS)
        self.assertRegex(result.message, r"\d+ YAML files parse")

    def test_does_not_apply_without_data_files(self) -> None:
        with temp_project({"src/main.cpp": ""}) as root:
            self.assertEqual(run_check(data_wellformed, make_context(root)), Result.skipped("not applicable to C++"))
        self.assertEqual(_run({"src/main.cpp": ""}), NOTHING_TO_JUDGE)

    def test_each_format_is_judged_and_the_results_are_labelled_by_format(self) -> None:
        files = {"a.json": "{}", "b.toml": "x = 1", "c.yml": "a: 1", "d.yaml": "", "e.xml": "<a/>", "f.xsd": "<s/>"}
        self.assertEqual(
            _run({**files, **CHECKED}).message,
            "JSON: 1 JSON file parses, and CI checks it with check-json; "
            "TOML: 1 TOML file parses, and CI checks it with check-toml; "
            "XML: 2 XML files parse, and CI checks them with check-xml; "
            "YAML: 3 YAML files parse, and CI checks them with check-yaml",
        )
        self.assertEqual(_run({"a.json": "[]"}).message, "1 JSON file parses today, but nothing in CI checks it")

    def test_a_format_with_no_product_lines_is_judged_beside_one_with_lines(self) -> None:
        """#959: the repository file is a tool's settings, no product lines; its TOML still FAILs, not raises."""
        files = {
            ".project_validator.toml": '[test-data]\n"data" = "fixtures"\n',
            "data/x.c": "int x;\n",
            **github_job("ubuntu-latest", "cmake -B build"),
        }
        with temp_project(files) as root:
            result = run_check(
                data_wellformed, Context(Project(root, named=read_named(root)), discover().providers, Options())
            )
        self.assertIs(result.status, Status.FAIL)
        self.assertTrue(
            result.message.startswith("TOML: 1 TOML file parses today, but nothing in CI checks it; YAML: ")
        )

    def test_each_unit_is_judged_and_a_finding_names_the_unit(self) -> None:
        workspace = {
            "Cargo.toml": '[workspace]\nmembers = ["crates/*"]\n',
            "crates/a/Cargo.toml": "[package\n",
            "crates/a/src/lib.rs": "",
        }
        result = _run(workspace)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "the root: 1 TOML file parses today, but nothing in CI checks it; crates/a: 1 TOML file does not parse",
        )
        self.assertEqual(
            result.details,
            (
                "the root: Cargo.toml",
                "the root: check it in CI: the check-toml pre-commit hook or taplo check",
                "crates/a: crates/a/Cargo.toml:1:9: Expected ']' at the end of a table declaration",
                "crates/a: fix crates/a/Cargo.toml so that it parses",
            ),
        )

    def test_a_test_suites_malformed_data_is_reported_but_not_judged(self) -> None:
        """Test data, often malformed on purpose, is listed but not judged; the product's own data is judged."""
        only_tests = _run(
            {"tests/data/bad.json": "{", "spec/fixtures/also.yaml": "a: [", "config.json": "{}", **CHECKED}
        )
        self.assertEqual(only_tests.status, Status.PASS)
        self.assertEqual(
            only_tests.message,
            "JSON: 1 JSON file parses, and CI checks it with check-json; "
            "YAML: 1 YAML file parses, and CI checks it with check-yaml",
        )
        self.assertEqual(len(only_tests.details), 2)
        self.assertTrue(only_tests.details[0].startswith("JSON: test data, not judged: tests/data/bad.json:1:2: "))
        self.assertTrue(only_tests.details[1].startswith("YAML: test data, not judged: spec/fixtures/also.yaml:1:"))
        with_product = _run({"tests/data/bad.json": "{", "a.json": "{"})
        self.assertEqual((with_product.status, with_product.message), (Status.FAIL, "1 JSON file does not parse"))
        self.assertTrue(with_product.details[0].startswith("a.json:1:2: "), with_product.details)
        self.assertTrue(with_product.details[1].startswith("test data, not judged: tests/data/bad.json:1:2: "))

    def test_reports_where_each_file_does_not_parse(self) -> None:
        self.assert_fails(
            # A missing value: every CPython words it alike (a trailing comma it does not).
            {"package.json": '{\n  "name": \n}\n', "Cargo.toml": "[package\n"},
            "JSON: package.json:3:1: Expecting value",
            "TOML: Cargo.toml:1:9: Expected ']' at the end of a table declaration",
        )
        self.assertEqual(_run({"a.json": "{", "b.json": "{}"}).message, "1 JSON file does not parse")

    def test_the_slot_fills_the_share_of_files_that_parse(self) -> None:
        """#933: a.json does not parse; b.json and c.json do."""
        [found] = _run({"a.json": "{", "b.json": "{}", "c.json": "{}"}).places
        self.assertEqual(found.result.fill, 2 / 3)

    def test_a_toml_error_without_a_position_is_reported_as_it_is(self) -> None:
        # tomllib always gives a position; an error without one is still reported.
        error = tomllib.TOMLDecodeError.__new__(tomllib.TOMLDecodeError)
        error.args = ("unreadable",)
        loads = tomllib.loads
        with mock.patch(
            "project_validator.ecosystems.data.tomllib.loads",
            side_effect=lambda text, **options: _raise(error) if text.rstrip() == "x = 1" else loads(text, **options),
        ):
            self.assert_fails({"a.toml": "x = 1\n"}, "a.toml: unreadable")

    def test_every_yaml_document_must_parse(self) -> None:
        self.assert_fails(
            {"docs.yaml": "a: 1\n---\nb: [2\n"}, "docs.yaml:4:1: expected ',' or ']', but got '<stream end>'"
        )

    def test_yaml_tags_of_any_tool_are_accepted(self) -> None:
        files = {".gitlab-ci.yml": "test:\n  script: !reference [.setup, script]\n", "stack.yaml": "Value: !Ref Name\n"}
        self.assertEqual(_run({**files, **CHECKED}).status, Status.PASS)

    def test_yaml_with_control_characters_does_not_parse(self) -> None:
        result = _run({"a.yml": "a: \x07\n"})
        self.assertEqual(result.status, Status.FAIL)
        self.assertRegex(result.details[0], r"^a\.yml: unacceptable character")

    def test_xml_must_be_well_formed(self) -> None:
        self.assert_fails({"pom.xml": "<project>\n  <name>app</project>\n"}, "pom.xml:2:14: mismatched tag")

    def test_xml_external_entities_are_never_read(self) -> None:
        document = (
            '<?xml version="1.0"?>\n<!DOCTYPE a SYSTEM "missing.dtd" [<!ENTITY e SYSTEM "missing.txt">]>\n<a>&e;</a>\n'
        )
        self.assertEqual(_run({"a.xml": document, **CHECKED}).status, Status.PASS)

    def test_json_with_comments_is_allowed_where_tools_allow_it(self) -> None:
        jsonc = '{\n  // the compiler\n  "url": "http://example.com/*x*/", /* block */\n  "list": [1, 2,],\n}\n'
        files = {
            "tsconfig.json": jsonc,
            "web/tsconfig.base.json": jsonc,
            ".vscode/settings.json": jsonc,
            "a.jsonc": jsonc,
        }
        self.assertEqual(_run(files).message, "4 JSON files parse today, but nothing in CI checks them")
        self.assert_fails(
            {"package.json": jsonc}, "package.json:2:3: Expecting property name enclosed in double quotes"
        )

    def test_comments_keep_the_positions_of_later_problems(self) -> None:
        self.assert_fails(
            {"a.jsonc": '{\n  /* one\n  two */ "a": 1\n  "b": 2\n}\n'}, "a.jsonc:4:3: Expecting ',' delimiter"
        )

    def test_files_must_be_utf_8(self) -> None:
        self.assert_fails({}, "a.json: not UTF-8 (invalid start byte at byte 1)", binary={"a.json": b'"\xff"'})
        self.assertEqual(_run(CHECKED, {"a.json": b"\xef\xbb\xbf{}"}).status, Status.PASS)

    def test_large_files_are_not_parsed(self) -> None:
        with mock.patch("project_validator.facts.wellformed.MAX_SIZE", 3):
            result = _run({"big.json": "[" * 10, "small.json": "{}"})
        self.assertEqual(result.message, "1 JSON file parses today, but nothing in CI checks it")
        self.assertIn("big.json: not parsed, larger than 0 MiB", result.details)

    def test_hidden_directories_are_product_data_but_tool_state(self) -> None:
        """Every hidden directory but tool state and caches is read (#810)."""
        result = _run({".github/workflows/ci.yml": "on: [push\n", ".cache/a.json": "{"})
        self.assertEqual((result.status, result.message), (Status.FAIL, "1 YAML file does not parse"))
        self.assertEqual(_run({".cache/a.json": "{", "deep/.venv/b.json": "{"}), NOTHING_TO_JUDGE)
        self.assertEqual(_run({"deep/.hidden/b.json": "{"}).message, "1 JSON file does not parse")

    def test_a_local_action_a_step_uses_is_read_by_github_actions(self) -> None:
        """GitHub Actions parses a local action's action.yml each time a step that can fail a change uses it (#708,
        cmake_template's .github/actions/setup_cache)."""
        action = {".github/actions/setup/action.yml": "runs:\n  using: composite\n  steps: []\n"}
        for uses in ("./.github/actions/setup", "./.github/actions/setup/"):
            with self.subTest(uses=uses):
                used = _run({**action, **github_steps(f"uses: {uses}")})
                self.assertEqual(
                    (used.status, used.message),
                    (Status.PASS, "2 YAML files parse, and CI reads them with GitHub Actions"),
                )
        scheduled = {GITHUB_WORKFLOW: GITHUB_WORKFLOW_ON_SCHEDULE_USING_THE_ACTION}
        self.assertEqual(_run({**action, **scheduled}).status, Status.FAIL)
        self.assertEqual(_run({**action, **github_steps("run: echo building")}).status, Status.FAIL)
        # A command not read may check it (docs/rules.md section 1, rule 2).
        self.assertEqual(_run({**action, **github_steps("run: ${{ inputs.check }}")}).status, Status.UNKNOWN)

    def test_the_repository_s_own_action_is_read_at_its_root(self) -> None:
        """`uses: ./` is the action whose action.yml is at the repository's root."""
        used = _run({"action.yml": "runs:\n  using: composite\n  steps: []\n", **github_steps("uses: ./")})
        self.assertEqual(
            (used.status, used.message), (Status.PASS, "2 YAML files parse, and CI reads them with GitHub Actions")
        )

    def test_excluded_and_vendored_directories_are_not_parsed(self) -> None:
        self.assertEqual(_run({"tests/fixtures/broken.json": "{"}, exclude="tests/fixtures"), NOTHING_TO_JUDGE)
        self.assertEqual(_run({"vendor/lib/a.json": "{"}), NOTHING_TO_JUDGE)
        self.assertEqual(
            _run({"vendor/lib/a.json": "{", "b.json": "{}"}).message,
            "1 JSON file parses today, but nothing in CI checks it",
        )

    def test_a_finding_about_auxiliary_data_fails_labelled(self) -> None:
        product = {f"config/{name}.json": "{}" for name in ("a", "b", "c")}
        with temp_project({"docs/nav.json": "{", "src/main.c": "", **product}) as root:
            result = data_wellformed.run(make_context(root, auxiliary=("docs",)))
        self.assertEqual(result.status, Status.FAIL)  # at half weight (#934)
        self.assertIn("(auxiliary: docs)", result.message)


def _judged(*parsed: str, checked_by: tuple[str, ...] = (), read_by: Mapping[str, str] | None = None) -> Result:
    """The judgement of TOML files that parse, with what CI checks them with or reads each with."""
    answer = WellformedAnswer(language="TOML", parsed=parsed, unread={}, checked_by=checked_by, read_by=read_by or {})
    return judge_wellformed(answer, allow_unknown=False)


class WordingTests(unittest.TestCase):
    """One file is "it", several are "them" (upstream #752)."""

    HINT = "in CI: the check-toml pre-commit hook or taplo check"

    def test_files_ci_checks_or_reads(self) -> None:
        self.assertEqual(
            [
                _judged("a.toml", checked_by=("taplo",)).message,
                _judged("a.toml", "b.toml", checked_by=("taplo", "check-toml")).message,
                _judged("a.toml", read_by={"a.toml": "pytest"}).message,
                _judged("a.toml", "b.toml", read_by={"a.toml": "pytest", "b.toml": "cargo"}).message,
            ],
            [
                "1 TOML file parses, and CI checks it with taplo",
                "2 TOML files parse, and CI checks them with taplo, check-toml",
                "1 TOML file parses, and CI reads it with pytest",
                "2 TOML files parse, and CI reads them with cargo, pytest",
            ],
        )

    def test_one_file_nothing_checks_beside_several_that_are_read(self) -> None:
        result = _judged("a.toml", "b.toml", "c.toml", read_by={"a.toml": "pytest", "c.toml": "cargo"})
        said = "1 TOML file parses today, but nothing in CI checks it (2 more are read by cargo, pytest)"
        self.assertEqual((result.status, result.message), (Status.FAIL, said))
        self.assertEqual(result.details, ("b.toml", f"check it {self.HINT}"))
        self.assertAlmostEqual(result.fill, 2 / 3)

    def test_several_files_nothing_checks_beside_one_that_is_read(self) -> None:
        result = _judged("a.toml", "b.toml", "c.toml", read_by={"a.toml": "pytest"})
        said = "2 TOML files parse today, but nothing in CI checks them (1 more is read by pytest)"
        self.assertEqual(result.message, said)
        self.assertEqual(result.details, ("b.toml", "c.toml", f"check them {self.HINT}"))
        self.assertAlmostEqual(result.fill, 1 / 3)

    def test_each_file_is_one_item(self) -> None:
        """An unchecked file and a broken one are absent, each beside a file that fills (#939)."""
        unchecked = _judged("a.toml", "b.toml", read_by={"b.toml": "cargo"})
        self.assertEqual(dict(unchecked.histogram), {("absent",): 0.5, (): 0.5})
        broken = WellformedAnswer(language="TOML", parsed=("b.toml",), problems=("a.toml:1:1: no value",), unread={})
        self.assertEqual(dict(judge_wellformed(broken, allow_unknown=False).histogram), {("absent",): 0.5, (): 0.5})

    def test_each_file_nothing_checks_is_a_detail_about_it(self) -> None:
        details = _judged("a.toml", "b.toml").details
        self.assertEqual([getattr(detail, "file", None) for detail in details], ["a.toml", "b.toml", None])

    def test_broken_test_data_is_noted_beside_a_pass(self) -> None:
        """Whatever checks or reads the judged files, and where nothing is asked to."""
        problem = "tests/bad.toml:1:1: no value"
        read = WellformedAnswer(
            language="TOML", parsed=("a.toml",), unread={}, test_problems=(problem,), read_by={"a.toml": "cargo"}
        )
        answers = {
            "1 TOML file parses, and CI reads it with cargo": read,
            "1 TOML file parses, and CI checks it with taplo": replace(read, checked_by=("taplo",)),
            "1 INI file parses": replace(read, language="INI", read_by={}),
        }
        for message, answer in answers.items():
            with self.subTest(message=message):
                result = judge_wellformed(answer, allow_unknown=False)
                self.assertEqual((result.status, result.message), (Status.PASS, message))
                self.assertEqual(result.details, (f"test data, not judged: {problem}",))

    def test_the_first_five_are_listed_and_the_rest_counted(self) -> None:
        names = tuple(f"{letter}.toml" for letter in "abcdefg")
        result = _judged(*names)
        self.assertEqual(result.message, "7 TOML files parse today, but nothing in CI checks them")
        self.assertEqual(result.details, (*names[:5], "and 2 more", f"check them {self.HINT}"))
        self.assertEqual(_judged(*names[:5]).details, (*names[:5], f"check them {self.HINT}"))
        self.assertEqual(result.fill, 0.0)


_DATA = {"lib/data.json": "{}", "etc/config.json": "{}"}
FORMATS = ("JSON", "YAML")
_NOTHING = "2 JSON files parse today, but nothing in CI checks them"
_CHECKED = "2 JSON files parse, and CI checks them with prettier"


def _json(
    files: Mapping[str, str], *steps: str, unit: str | None = None, allow_unknown: bool = False, format_: str = "JSON"
) -> Result:
    """The judgement of the JSON files (or `format_`'s; of `unit`) of a project whose CI runs `steps`."""
    with temp_project({**files, **github_job("ubuntu-latest", *steps)}) as root:
        answer = wellformed_answer(format_, make_context(root).facts, unit)
    return judge_wellformed(answer, allow_unknown=allow_unknown)


class AnswerTests(unittest.TestCase):
    def _answer(self, files: Mapping[str, str], *steps: str, unit: str | None = None) -> WellformedAnswer:
        with temp_project({**files, **github_job("ubuntu-latest", *steps)}) as root:
            return wellformed_answer("JSON", make_context(root).facts, unit)

    def test_it_is_of_the_unit_asked_or_of_the_project(self) -> None:
        self.assertEqual((self._answer(_DATA).unit, self._answer(_DATA, unit="lib").unit), (".", "lib"))

    def test_a_settings_file_that_does_not_parse_is_read_by_no_tool(self) -> None:
        files = {"package.json": '{"name": "a"}', "a.ts": "let a = 1;\n", ".eslintrc.json": "{", "tsconfig.json": "{}"}
        answer = self._answer(files, "npx eslint .", "npx tsc --noEmit")
        self.assertEqual((dict(answer.read_by), len(answer.problems)), ({"tsconfig.json": "tsc"}, 1))

    def test_the_project_file_a_tsc_run_names_is_read_by_it(self) -> None:
        """Whatever its name (upstream #946); one no run names is not."""
        files = {"package.json": '{"name": "a"}', "a.ts": "let a = 1;\n", "tsconfig.json": "{}"}
        files |= {"web/tsconfig.worker.json": "{}", "tsconfig.other.json": "{}"}
        answer = self._answer(files, "cd web && npx tsc -p tsconfig.worker.json", "npx tsc --noEmit")
        self.assertEqual(dict(answer.read_by), {"tsconfig.json": "tsc", "web/tsconfig.worker.json": "tsc"})


class FormatterReachTests(unittest.TestCase):
    """A formatter's run checks the data files it reaches, by its settings and arguments, as for code (upstream
    #749)."""

    def test_a_formatter_that_reaches_every_file_checks_them(self) -> None:
        for step in ("prettier --check .", "prettier . -c", "biome ci", "biome lint ."):
            with self.subTest(step=step):
                tool = step.split()[0]
                self.assertEqual(_json(_DATA, step).message, f"2 JSON files parse, and CI checks them with {tool}")

    def test_a_formatter_checks_the_files_its_settings_include(self) -> None:
        settings = {"biome.json": json.dumps({"files": {"includes": ["lib/**"]}})}
        result = _json({**_DATA, **settings}, "biome check .")
        # Its settings file it reads on every run.
        said = "1 JSON file parses today, but nothing in CI checks it (2 more are read by biome)"
        self.assertEqual((result.status, result.message), (Status.FAIL, said))
        self.assertEqual(result.details[0], "etc/config.json")

    def test_a_formatter_checks_the_paths_its_command_names(self) -> None:
        result = _json(_DATA, "prettier lib --check")
        said = "1 JSON file parses today, but nothing in CI checks it (1 more is read by prettier)"
        self.assertEqual((result.status, result.message), (Status.FAIL, said))
        self.assertEqual(result.details[0], "etc/config.json")
        # Two runs that reach every file between them check them all.
        self.assertEqual(_json(_DATA, "prettier lib --check", "prettier etc --check").message, _CHECKED)

    def test_checkers_are_named_in_the_order_ci_runs_them(self) -> None:
        for steps, named in (
            (("prettier --check .", "check-json ."), "prettier, check-json"),
            (("check-json .", "prettier --check ."), "check-json, prettier"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(_json(_DATA, *steps).message, f"2 JSON files parse, and CI checks them with {named}")

    def test_each_format_is_asked_of_the_runs_on_its_own_files(self) -> None:
        """A run that names no JSON file is no run on JSON, and one on YAML all the same."""
        files = {"lib/data.json": "{}", "etc/a.yaml": "a: 1\n", **github_job("ubuntu-latest", "prettier etc -c")}
        with temp_project(files) as root:
            facts = make_context(root).facts
            said = [judge_wellformed(wellformed_answer(name, facts), allow_unknown=False).message for name in FORMATS]
        self.assertEqual(
            said,
            [
                "1 JSON file parses today, but nothing in CI checks it",
                "2 YAML files parse, and CI reads them with GitHub Actions, prettier",
            ],
        )

    def test_a_formatter_is_asked_only_of_the_formats_it_parses(self) -> None:
        result = _json({"a.toml": "a = 1\n"}, "prettier --check .", format_="TOML")
        self.assertEqual(result.message, "1 TOML file parses today, but nothing in CI checks it")

    def test_a_formatter_whose_run_reaches_no_file_checks_none(self) -> None:
        for files, step in (
            ({".prettierignore": "*.json\n"}, "prettier --check ."),  # its settings leave them all out
            ({"docs/x.md": "x\n"}, "prettier docs --check"),  # none of them is among its paths
            ({}, "prettier --check . || true"),  # it cannot fail CI
            ({}, "check-json . || true"),  # nor can this parser
            ({}, "prettier --write ."),  # it only rewrites
        ):
            with self.subTest(step=step):
                self.assertEqual(_json({**_DATA, **files}, step).message, _NOTHING)

    def test_a_run_in_another_unit_checks_only_that_unit_s_files(self) -> None:
        files = {**_DATA, "web/package.json": '{"name": "web"}', "web/index.js": "export const a = 1;\n"}
        for step, tool in (("cd web && npx prettier --check .", "prettier"), ("cd web && npx biome ci", "biome")):
            with self.subTest(step=step):
                self.assertEqual(_json(files, step, unit=".").message, _NOTHING)
                said = f"1 JSON file parses, and CI checks it with {tool}"
                self.assertEqual(_json(files, step, unit="web").message, said)

    def test_a_broken_file_a_formatter_reaches_names_it(self) -> None:
        gate = "CI seems to check them with prettier, yet this got through: it is not in effect"
        self.assertIn(gate, _json({**_DATA, "lib/bad.json": "{"}, "prettier --check .").details)
        self.assertNotIn(gate, _json({**_DATA, "lib/bad.json": "{"}, "prettier etc --check").details)

    def test_each_formatter_a_broken_file_got_past_is_named(self) -> None:
        details = _json({**_DATA, "lib/bad.json": "{"}, "prettier --check .", "npx biome ci").details
        self.assertIn("CI seems to check them with prettier, biome, yet this got through: it is not in effect", details)

    def test_several_broken_files_are_said_in_the_plural(self) -> None:
        found = _json({**_DATA, "lib/a.json": "{", "lib/b.json": "{"})
        self.assertEqual(found.message, "2 JSON files do not parse")
        self.assertIn("fix lib/a.json, lib/b.json so that they parse", found.details)
        self.assertIn("fix lib/a.json so that it parses", _json({**_DATA, "lib/a.json": "{"}).details)


class ParserReachTests(unittest.TestCase):
    """A parser's run checks the data files it names, as a formatter's does (upstream #759)."""

    @staticmethod
    def one(parser: str) -> str:
        return f"1 JSON file parses today, but nothing in CI checks it (1 more is read by {parser})"

    def test_a_parser_checks_the_files_its_command_names(self) -> None:
        for step in (
            "jsonlint lib/data.json",
            "check-jsonschema --schemafile s.json lib/data.json",
            "jq . lib/data.json",
        ):
            with self.subTest(step=step):
                result = _json(_DATA, step)
                self.assertEqual((result.status, result.message), (Status.FAIL, self.one(step.split()[0])))
                self.assertEqual(result.details[0], "etc/config.json")
        both = "2 JSON files parse, and CI checks them with "
        self.assertEqual(_json(_DATA, "jsonlint lib/data.json etc/config.json").message, f"{both}jsonlint")
        self.assertEqual(_json(_DATA, "jq -r .version lib/data.json etc/config.json").message, f"{both}jq")
        # Options come before jq's filter (`.` is no path), and with none it is given no file.
        self.assertEqual(_json(_DATA, "jq -e . lib/data.json").message, self.one("jq"))
        # Given no file, a parser reads its standard input.
        stdin = ("jq -r", "jq .", "curl -s https://x.test/a.json | jq .version", "jsonlint", "jq --arg n v .", "yq .a")
        for step in stdin:
            with self.subTest(step=step):
                self.assertEqual(_json(_DATA, step).message, _NOTHING)
        # A subcommand program's options before its subcommand, with their values.
        for step in ("frictionless --opt=x validate lib/data.json", "frictionless --opt x validate lib/data.json"):
            with self.subTest(step=step):
                self.assertEqual(_json(_DATA, step).message, self.one("frictionless"))

    def test_a_parser_hook_checks_the_files_it_selects(self) -> None:
        hook = (
            "repos:\n  - repo: https://github.com/pre-commit/pre-commit-hooks\n    rev: v4.6.0\n    hooks:\n"
            "      - id: check-json\n        files: ^lib/\n"
        )
        result = _json({**_DATA, ".pre-commit-config.yaml": hook}, "pre-commit run --all-files")
        self.assertEqual((result.status, result.message), (Status.FAIL, self.one("check-json")))

    def test_a_published_schema_validator_is_named(self) -> None:
        dependabot = {".github/dependabot.yml": "version: 2\nupdates: []\n"}
        hook = (
            "repos:\n  - repo: https://github.com/python-jsonschema/check-jsonschema\n    rev: 0.29.0\n    hooks:\n"
            "      - id: check-dependabot\n"
        )
        form = {".github/ISSUE_TEMPLATE/bug.yml": "name: Bug\ndescription: A bug\nbody: []\n"}
        line = "check-jsonschema --builtin-schema vendor.github-issue-forms './.github/ISSUE_TEMPLATE/*.yml'"
        for files, step, by in (
            (
                {**dependabot, ".pre-commit-config.yaml": hook},
                "pre-commit run --all-files",
                "check-dependabot, pre-commit",
            ),
            # A glob from `./` matches too.
            (form, line, "check-jsonschema"),
        ):
            with self.subTest(by=by):
                self.assertTrue(_run({**files, **github_job("ubuntu-latest", step)}).message.endswith(f"Actions, {by}"))

    def test_a_parser_run_on_a_file_outside_the_checkout_checks_none(self) -> None:
        for path in ('"$RUNNER_TEMP/base.json"', "/opt/base.json", "../base.json"):
            with self.subTest(path=path):
                result = _json(_DATA, f"jq -r .properties.version.const {path}")
                self.assertEqual((result.status, result.message), (Status.FAIL, _NOTHING))

    def test_what_a_parser_names_is_unknown_where_it_cannot_be_read(self) -> None:
        result = _json(_DATA, "jsonlint $FILES")
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertEqual(result.details[0], "not read: what jsonlint reaches: its files are `$FILES`")


_DOCKERFILE = "FROM alpine\nRUN true\n"
_PYPROJECT = "[project]\nname = 'p'\n"


class BuildToolReachTests(unittest.TestCase):
    """A build tool CI runs credits the build files it reads, not every file of their names (#866)."""

    def test_an_image_build_reads_its_context_s_dockerfile_or_the_one_it_names(self) -> None:
        cases = (
            ({"Dockerfile": _DOCKERFILE, "sub/Dockerfile": _DOCKERFILE}, "docker build .", Status.FAIL),
            ({"sub/Dockerfile": _DOCKERFILE}, "docker build sub", Status.PASS),
            ({"sub/Containerfile": _DOCKERFILE}, "cd sub && podman build .", Status.PASS),
            ({"Dockerfile.dev": _DOCKERFILE}, "docker build -f Dockerfile.dev .", Status.PASS),
            ({"app.Dockerfile": _DOCKERFILE}, "docker buildx build -t x --file=app.Dockerfile .", Status.PASS),
            ({"app.Dockerfile": _DOCKERFILE}, "docker build -t x app.Dockerfile", Status.FAIL),
            ({"Dockerfile": _DOCKERFILE}, "docker build -f - .", Status.FAIL),
            ({"Dockerfile": _DOCKERFILE}, "docker build https://github.com/a/b.git", Status.FAIL),
            ({"Dockerfile": _DOCKERFILE}, "docker build -", Status.FAIL),
            # An option not known to take a value hides no context.
            ({"Dockerfile": _DOCKERFILE}, "docker build . --cpu-shares 2", Status.PASS),
            # With no context, no Dockerfile.
            ({"build/Dockerfile": _DOCKERFILE}, "docker build --tag x", Status.FAIL),
        )
        for files, step, status in cases:
            with self.subTest(step=step, files=sorted(files)):
                self.assertIs(_run({**files, **github_job("ubuntu-latest", step)}).status, status)
        result = _run(
            {"Dockerfile": _DOCKERFILE, "sub/Dockerfile": _DOCKERFILE, **github_job("ubuntu-latest", "docker build .")}
        )
        self.assertIn("sub/Dockerfile", result.details[0])

    def test_build_push_action_reads_the_file_it_is_given(self) -> None:
        step = {"uses": "docker/build-push-action@v6", "with": {"file": "docker/app.Dockerfile"}}
        workflow = json.dumps({"on": "pull_request", "jobs": {"b": {"runs-on": "ubuntu-latest", "steps": [step]}}})
        files = {"docker/app.Dockerfile": _DOCKERFILE, GITHUB_WORKFLOW: workflow}
        self.assertIs(_run(files).status, Status.PASS)

    def test_a_build_tool_reads_the_build_file_where_it_runs_or_where_it_is_pointed(self) -> None:
        both = {"pyproject.toml": _PYPROJECT, "sub/pyproject.toml": _PYPROJECT}
        for step, status in (
            ("pip install .", Status.FAIL),
            ("pip install . ./sub", Status.PASS),
            # From below, the one above is read too.
            ("cd sub && pytest", Status.PASS),
        ):
            with self.subTest(step=step):
                self.assertIs(_run({**both, **github_job("ubuntu-latest", step)}).status, status)
        inner = {"sub/inner/pyproject.toml": _PYPROJECT}
        for files, step, status in (
            ({"pyproject.toml": _PYPROJECT}, "echo hi", Status.FAIL),
            # A program reads it only with the words its entry names.
            ({"pyproject.toml": _PYPROJECT}, "pip freeze", Status.FAIL),
            ({"pyproject.toml": _PYPROJECT}, "tox", Status.PASS),
            # Only files of the entry's names.
            ({"pyproject.toml": _PYPROJECT, "conf/other.toml": "a = 1\n"}, "pip install .", Status.FAIL),
            # A folder given is from where the command runs.
            (inner, "cd sub && pip install ./inner", Status.PASS),
            ({"sub/pyproject.toml": _PYPROJECT}, "pytest sub", Status.PASS),
        ):
            with self.subTest(step=step, files=sorted(files)):
                self.assertIs(_run({**files, **github_job("ubuntu-latest", step)}).status, status)

    def test_a_workspace_build_reads_its_members_build_files(self) -> None:
        crates = {
            "Cargo.toml": '[workspace]\nmembers = ["a"]\n',
            "a/Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n',
            "a/src/lib.rs": "",
        }
        self.assertIs(_run({**crates, **github_job("ubuntu-latest", "cargo build")}).status, Status.PASS)
        self.assertIs(_run({**crates, **github_job("ubuntu-latest", "cd a && cargo build")}).status, Status.PASS)
        # A program refusing an invalid file (policy/published_schemas.toml) reads it where it runs too.
        crate = '[package]\nname = "c"\nversion = "0.1.0"\n'
        two = {"sub/Cargo.toml": crate, "sub/src/lib.rs": "", "other/Cargo.toml": crate, "other/src/lib.rs": ""}
        self.assertIs(_run({**two, **github_job("ubuntu-latest", "cd sub && cargo build")}).status, Status.FAIL)
        locks = {"sub/package-lock.json": "{}\n", "other/package-lock.json": "{}\n"}
        self.assertIs(_run({**locks, **github_job("ubuntu-latest", "cd sub && npm ci")}).status, Status.FAIL)
        self.assertIs(
            _run({**locks, **github_job("ubuntu-latest", "npm ci", "cd other && npm ci")}).status, Status.FAIL
        )
        self.assertIs(_run({"package-lock.json": "{}\n", **github_job("ubuntu-latest", "npm ci")}).status, Status.PASS)
        # A step that cannot fail CI validates nothing.
        advisory = {"runs-on": "ubuntu-latest", "steps": [{"run": "npm ci", "continue-on-error": True}]}
        workflow = json.dumps({"on": "pull_request", "jobs": {"b": advisory}})
        self.assertIs(_run({"package-lock.json": "{}\n", GITHUB_WORKFLOW: workflow}).status, Status.FAIL)
        # A tool's settings apply wherever they are.
        settings = {".github/renovate.json": '{"extends": []}\n'}
        step = "npx renovate-config-validator"
        self.assertIs(_run({**settings, **github_job("ubuntu-latest", step)}).status, Status.PASS)
        pom = "<project><modelVersion>4.0.0</modelVersion></project>\n"
        modules = {"ws/pom.xml": pom, "ws/a/pom.xml": pom}
        self.assertIs(_run({**modules, **github_job("ubuntu-latest", "cd ws && mvn verify")}).status, Status.PASS)


class OtherParserTests(unittest.TestCase):
    """Linters and validators of data parse the files they are given, and build tools read their build files
    (upstream #759)."""

    def test_validators_parse_the_files_they_name(self) -> None:
        cases = {
            "JSON": (
                'npx --yes ajv-cli test -s lib/data.json -d "etc/*.json" --valid',
                "pipx run frictionless validate lib/data.json etc/config.json",
            ),
            "YAML": (
                "pipx run ansible-lint --profile production",
                "npx --yes @redocly/cli lint lib/data.yaml etc/config.yaml",
            ),
        }
        for format_, steps in cases.items():
            files = {f"lib/data.{format_.lower()}": "{}", f"etc/config.{format_.lower()}": "{}"}
            for step in steps:
                with self.subTest(step=step):
                    self.assertEqual(_json(files, step, format_=format_).status, Status.PASS)

    def test_a_structure_test_parses_its_configuration(self) -> None:
        files = {"structure-tests.yaml": "a: 1\n"}
        step = "container-structure-test test --image shop:ci --config structure-tests.yaml"
        self.assertEqual(_json(files, step, format_="YAML").status, Status.PASS)

    def test_build_tools_read_their_build_files(self) -> None:
        cases = {
            "pubspec.yaml": "dart pub get",
            "analysis_options.yaml": "dart analyze",
            "buf.yaml": "buf lint",
            "charts/a/Chart.yaml": "helm lint charts/a",
            "charts/a/values.yaml": "helm lint charts/a",
            "src/App/packages.lock.json": "dotnet restore --locked-mode",
        }
        for path, step in cases.items():
            with self.subTest(path=path):
                format_ = "JSON" if path.endswith(".json") else "YAML"
                result = _json({path: "{}"}, step, format_=format_)
                # The workflow is YAML that GitHub Actions reads.
                self.assertEqual(result.status, Status.PASS)
                self.assertTrue(result.message.endswith(f" {step.split()[0]}"), result.message)

    def test_prettier_with_the_xml_plugin_parses_xml(self) -> None:
        files = {"xslt/total.xsl": "<a/>", "data/b.xml": "<b/>"}
        for plugin in ("--plugin=@prettier/plugin-xml", "--plugin @prettier/plugin-xml"):
            step = f"npx --yes prettier {plugin} --check xslt data"
            with self.subTest(step=step):
                message = _json(files, step, format_="XML").message
                self.assertEqual(message, "2 XML files parse, and CI checks them with prettier")
        self.assertEqual(_json(files, "npx --yes prettier --check xslt data", format_="XML").status, Status.FAIL)


class FormatterUnknownTests(unittest.TestCase):
    """Where what a formatter's run reaches is not known, whether CI checks the files it may reach is unknown."""

    UNKNOWN = "whether CI checks 2 JSON files is unknown: some of what it runs could not be read"

    def test_a_configuration_read_line_by_line_hides_no_check(self) -> None:
        """Each of its lines is read as a command: what none of them checks is not checked."""
        steps = "    steps:\n      - run: prettier --check src\n   bad: [\n"
        workflow = {GITHUB_WORKFLOW: f"jobs:\n  a:\n    runs-on: ubuntu-latest\n{steps}"}
        result = _run({**workflow, "a.json": "{}\n", "src/b.json": "{}\n", "package.json": "{}\n"})
        self.assertTrue(result.message.startswith("JSON: 2 JSON files parse today, but nothing in CI checks them"))

    def test_files_only_a_run_of_unknown_files_could_reach(self) -> None:
        files = {**_DATA, "tests/data/bad.json": "{"}
        result = _json(files, "prettier $FILES --check")
        self.assertEqual((result.status, result.message), (Status.UNKNOWN, self.UNKNOWN))
        self.assertEqual(result.details[0], "not read: what prettier reaches: its files are `$FILES`")
        self.assertTrue(result.details[1].startswith("test data, not judged: tests/data/bad.json:1:2: "))
        allowed = _json(files, "prettier $FILES --check", allow_unknown=True)
        self.assertEqual((allowed.status, allowed.message), (Status.FAIL, _NOTHING))

    def test_a_run_of_unknown_files_is_asked_only_of_the_files_left_that_it_could_reach(self) -> None:
        unknown = "prettier $FILES --check"
        self.assertEqual(_json(_DATA, unknown, "prettier --check .").message, _CHECKED)
        # Its settings keep it from `etc/`: the one file left there is not its to check.
        ignored = {**_DATA, ".prettierignore": "etc/\n"}
        said = "1 JSON file parses today, but nothing in CI checks it (1 more is read by prettier)"
        self.assertEqual(_json(ignored, unknown, "prettier lib --check").message, said)
        # One of the two files left is enough.
        self.assertEqual(_json(ignored, unknown).message, self.UNKNOWN)

    def test_a_run_the_checkout_does_not_settle(self) -> None:
        steps = [{"run": "prettier --check .", "if": "secrets.TOKEN != ''"}]
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": steps}}})}
        with temp_project({**_DATA, **workflow}) as root:
            facts = make_context(root).facts
            for unit in (None, "."):
                with self.subTest(unit=unit):
                    result = judge_wellformed(wellformed_answer("JSON", facts, unit), allow_unknown=False)
                    self.assertEqual((result.status, result.message), (Status.UNKNOWN, self.UNKNOWN))
                    self.assertIn("runs only if", result.details[0])

    def test_settings_of_a_formatter_ci_runs_that_could_not_be_read(self) -> None:
        files = {"a.yaml": "a: 1\n", "lib/b.yaml": "b: 1\n", "package.json": "{"}
        result = _json(files, "prettier lib --check", format_="YAML")
        said = "whether CI checks 1 YAML file is unknown: some of what it runs could not be read"
        self.assertEqual((result.status, result.message), (Status.UNKNOWN, said))
        self.assertTrue(result.details[0].startswith("not read: the prettier settings: "), result.details)
        # Settings of a formatter CI does not run hide nothing.
        idle = _json(files, "true", format_="YAML")
        self.assertEqual(
            idle.message, "2 YAML files parse today, but nothing in CI checks them (1 more is read by GitHub Actions)"
        )

    def test_a_tool_reads_its_settings_only_where_it_can_fail_ci(self) -> None:
        files = {"a.json": "{}", ".eslintrc.json": "{}", "package.json": '{"name": "a"}', "a.js": "x\n"}
        self.assertIn("(1 more is read by eslint)", _json(files, "npx eslint .").message)
        self.assertNotIn("read by", _json(files, "npx eslint . || true").message)

    def test_a_ci_linter_ci_runs_reads_its_settings_file(self) -> None:
        """zizmor and actionlint read their own settings on every run (upstream #944)."""
        for linter, settings in (("zizmor .github", ".github/zizmor.yml"), ("actionlint", ".github/actionlint.yaml")):
            with self.subTest(linter=linter):
                result = _json({"a.yaml": "a: 1\n", settings: "rules: {}\n"}, linter, format_="YAML")
                self.assertIn(f"(2 more are read by GitHub Actions, {linter.split()[0]})", result.message)


class DeepJsonTests(unittest.TestCase):
    """JSON nested deeper than Python's parser recurses is read without recursion."""

    def test_deeply_nested_json_parses(self) -> None:
        deep = "[" * 100_000 + "]" * 100_000
        files = {"deep.json": deep, "object.json": '{"a":' * 50_000 + "1" + "}" * 50_000, **CHECKED}
        with temp_project(files) as root:
            self.assertEqual(data_wellformed.run(make_context(root)).status, Status.PASS)

    def test_deeply_nested_malformed_json_fails_where_it_breaks(self) -> None:
        cases = {"[" * 100_000 + "]" * 99_999: ":1:200000", "[" * 100_000 + "1 2" + "]" * 100_000: ":1:100003"}
        for text, where in cases.items():
            with self.subTest(where=where), temp_project({"deep.json": text}) as root:
                result = data_wellformed.run(make_context(root))
                self.assertEqual(result.status, Status.FAIL)
                # Python's parser may or may not read it (C stack depth): either way it says where it breaks.
                detail, _fix = result.details
                self.assertTrue(detail.startswith(f"deep.json{where}: "), detail)
        for text in ('{"a":' * 5000 + "[1]:2" + "}" * 5000, '{"a"' * 5000, "[" * 5000 + "}" * 5000):
            with self.subTest(text=text[:12]), temp_project({"deep.json": text}) as root:
                self.assertEqual(data_wellformed.run(make_context(root)).status, Status.FAIL)
