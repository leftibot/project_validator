from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import patch

from project_validator import gitignore, yaml_support
from project_validator.cli import EXIT_FAILURE, EXIT_SUCCESS, EXIT_USAGE, main
from project_validator.ecosystems import applies_to
from project_validator.facts import Fact
from project_validator.facts.wellformed import parsed_formats
from project_validator.plugins import discover
from project_validator.support_matrix import render, support_matrix
from project_validator.views import console as console_view
from tests.layouts.model import ProjectLayout
from tests.support import (
    BARE_PROJECT,
    C_FAMILY_LAYOUTS,
    C_FAMILY_ONLY_LAYOUTS,
    CI_FILES,
    CONTENT_CHECKS,
    FIXTURES,
    OTHER_LANGUAGE_LAYOUTS,
    PROJECT_LAYOUTS,
    WELL_CONFIGURED,
    WELL_CONFIGURED_PYTHON,
    capped,
    json_output,
    layout_project,
    make_context,
    requires_rich,
    temp_project,
    well_configured,
)

# The checks of languages; a format's check (data-wellformed) applies wherever there are data files, CI included.
# The checks of some languages (or formats a tool validates), not of every project nor of every data file's format.
LANGUAGE_SPECIFIC_CHECKS = tuple(found for found in discover().checks if found.languages - parsed_formats())
# The checks that apply to the C++ fixture: those of every project, and of its languages and the formats its CI
# configuration is in (YAML); the fixture passes them all.
_CXX_FIXTURE_NAMES = make_context(FIXTURES / "well_configured_cpp").structure.languages_and_formats
PASSING_IN_C_CPP = [
    found
    for found in discover().checks
    if (not found.languages or found.languages & _CXX_FIXTURE_NAMES) and found.name not in CONTENT_CHECKS
]
COMPILER_CHECKS = ",".join(found.name for found in LANGUAGE_SPECIFIC_CHECKS)
# Language -> the language-specific checks that do not apply to it.
NOT_APPLICABLE = {
    language: {found.name for found in LANGUAGE_SPECIFIC_CHECKS if language not in found.languages}
    for layout in OTHER_LANGUAGE_LAYOUTS
    for language in layout.languages
}


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def run_cli(*arguments: str, terminal: bool = False) -> tuple[int, str, str]:
    stdout, stderr = Terminal() if terminal else io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


class CliTests(unittest.TestCase):
    def test_list(self) -> None:
        code, output, _ = run_cli("--list")
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("platform-matrix", output)

    def test_well_configured_project_passes(self) -> None:
        for layout in C_FAMILY_ONLY_LAYOUTS:
            with layout_project(self, layout, WELL_CONFIGURED) as root:
                code, output, _ = run_cli(str(root))
                self.assertEqual(code, EXIT_SUCCESS, output)
                self.assertIn("[PASS] coverage:", output)

    def test_well_configured_projects_in_other_languages_pass_strictly(self) -> None:
        for layout in OTHER_LANGUAGE_LAYOUTS:
            with layout_project(self, layout, well_configured(layout)) as root:
                # The profile's well-configured project may add languages of its own to the layout's (C# to F#).
                languages = set(json_output(run_cli("--map", str(root))[1], "map")["languages"])
                # A check no tool the validator knows lets the language pass is left out (`CEILINGS`).
                skipped = ["--skip", ",".join(sorted(cannot))] if (cannot := capped(languages)) else []
                code, output, _ = run_cli("--strict", *skipped, str(root))
                self.assertEqual(code, EXIT_SUCCESS, output)
                for found in LANGUAGE_SPECIFIC_CHECKS:
                    if found.name in cannot:
                        continue
                    status = "PASS" if found.languages & languages else "SKIP"
                    self.assertIn(f"[{status}] {found.name}:", output)

    def test_mixed_language_project_passes_when_every_language_is_well_configured(self) -> None:
        python = {
            "pyproject.toml": "[tool.coverage.run]\nbranch = true\n[tool.coverage.report]\nfail_under = 80\n",
            "tests/test_bindings.py": "",
            ".github/workflows/python.yml": WELL_CONFIGURED_PYTHON[".github/workflows/ci.yml"],
        }
        mixed = [layout for layout in C_FAMILY_LAYOUTS if layout not in C_FAMILY_ONLY_LAYOUTS]
        # ci-build-types is left out: a Python-only job on a runner counts as a C or C++ build with its default
        # compiler.
        judged_per_language = "compiler-warnings,coverage,tests-run,hardening,platform-matrix"
        for layout in mixed:
            with layout_project(self, layout, {**WELL_CONFIGURED, **python}) as root:
                code, output, _ = run_cli("--only", judged_per_language, str(root))
                self.assertEqual(code, EXIT_SUCCESS, output)
                self.assertIn("[PASS] coverage: C++: branch coverage is gated with gcovr", output)

    def test_bare_project_fails(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout, BARE_PROJECT) as root:
                code, output, _ = run_cli(str(root))
                self.assertEqual(code, EXIT_FAILURE)
                self.assertIn("[FAIL] ci-present:", output)

    def test_json_output_with_only(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout, BARE_PROJECT) as root:
                code, output, _ = run_cli("--format", "json", "--only", "ci-present,coverage", str(root))
                self.assertEqual(code, EXIT_FAILURE)
                self.assertEqual(
                    [entry["check"] for entry in json_output(output, "results")], ["ci-present", "coverage"]
                )

    def test_the_json_holds_the_score_only_when_asked(self) -> None:
        with temp_project(BARE_PROJECT) as root:
            for extra, keys in (((), ["format", "version", "results", "about", "notes"]), (("--score",), ["score"])):
                with self.subTest(extra=extra):
                    output = run_cli("--format", "json", "--only", "ci-present", *extra, str(root))[1]
                    self.assertEqual(list(json.loads(output))[-len(keys) :], keys)

    def test_an_unknown_answer_is_an_error_unless_allowed(self) -> None:
        # Jenkinsfiles are scanned heuristically, so what their jobs run is not known for certain.
        files = {"main.c": "int main(void) { return 0; }\n", "Jenkinsfile": "sh 'gcovr'\n"}
        with temp_project(files) as root:
            code, output, _ = run_cli("--only", "coverage", str(root))
            self.assertEqual(code, EXIT_FAILURE)
            self.assertIn("[UNKNOWN] coverage: whether CI measures branch coverage is unknown", output)
            code, output, _ = run_cli("--only", "coverage", "--allow-unknown", str(root))
            self.assertEqual(code, EXIT_FAILURE)
            self.assertIn("[FAIL] coverage: no branch coverage measurement found in what CI runs", output)

    def test_skipping_every_failure_succeeds(self) -> None:
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout, BARE_PROJECT) as root:
                results = json_output(run_cli("--format", "json", str(root))[1], "results")
                failing = ",".join(entry["check"] for entry in results if entry["status"] in ("FAIL", "UNKNOWN"))
                self.assertEqual(run_cli("--skip", failing, str(root))[0], EXIT_SUCCESS)

    def test_a_failing_extractor_is_one_error_on_stderr_and_fails_the_run(self) -> None:
        def failing(project: object) -> Iterator[Fact]:
            raise RuntimeError("boom")

        with temp_project({"CMakeLists.txt": "project(x CXX)\n"}) as root:
            with patch("project_validator.facts.structure.structure_facts", failing):
                code, output, errors = run_cli(str(root))
            self.assertEqual(code, EXIT_FAILURE)
            self.assertIn("[UNKNOWN] coverage: not judged: the facts could not be extracted", output)
            cause = "error: the facts could not be extracted: the project's structure raised RuntimeError: boom"
            self.assertEqual(errors.count(cause), 1)
            self.assertEqual(errors.count("Traceback (most recent call last)"), 1)
            self.assertIn("RuntimeError: boom", errors)
            with patch("project_validator.facts.structure.structure_facts", failing):
                code, output, errors = run_cli("--facts", str(root))
            self.assertEqual((code, output), (EXIT_FAILURE, ""))
            self.assertIn(cause, errors)

    def test_map_prints_the_project_structure(self) -> None:
        code, output, _ = run_cli("--map", str(FIXTURES / "well_configured_cpp"))
        self.assertEqual(code, EXIT_SUCCESS)
        mapped = json_output(output, "map")
        self.assertEqual(mapped["languages"], ["C++"])
        self.assertIn("GitHub Actions", mapped["ci"]["providers"])

    def assert_map_matches_layout(self, layout: ProjectLayout, *arguments: str) -> dict[str, Any]:
        code, output, _ = run_cli("--map", *arguments)
        self.assertEqual(code, EXIT_SUCCESS)
        mapped: dict[str, Any] = json_output(output, "map")
        self.assertEqual(mapped["languages"], sorted(layout.languages))
        self.assertEqual(mapped["build_systems"], sorted(layout.build_systems))
        return mapped

    def test_map_prints_every_layout_with_every_ci_provider(self) -> None:
        for layout in PROJECT_LAYOUTS:
            for provider, path in CI_FILES.items():
                with layout_project(self, layout, {path: "jobs: {}\n"}, ci=provider) as root:
                    mapped = self.assert_map_matches_layout(layout, str(root))
                    self.assertEqual(mapped["ci"]["providers"], [provider])

    def test_compiler_checks_are_skipped_only_where_they_do_not_apply(self) -> None:
        for layout in OTHER_LANGUAGE_LAYOUTS:
            [language] = layout.languages
            for provider, path in CI_FILES.items():
                with layout_project(self, layout, {path: "jobs: {}\n"}, ci=provider) as root:
                    code, output, _ = run_cli("--only", COMPILER_CHECKS, str(root))
                    expected = NOT_APPLICABLE[language] | layout.skipped
                    # A language none of the checks applies to yet (a new profile) has nothing to fail.
                    applying = set(COMPILER_CHECKS.split(",")) - expected
                    self.assertEqual(code, EXIT_FAILURE if applying else EXIT_SUCCESS, output)
                    for name in COMPILER_CHECKS.split(","):
                        skipped = f"[SKIP] {name}:" in output
                        self.assertEqual(skipped, name in expected, name)

    def test_compiler_checks_run_for_c_family_languages(self) -> None:
        for layout in C_FAMILY_LAYOUTS:
            with layout_project(self, layout, {".github/workflows/ci.yml": "jobs: {}\n"}) as root:
                code, output, _ = run_cli("--only", COMPILER_CHECKS, str(root))
                self.assertEqual(code, EXIT_FAILURE, output)
                for found in LANGUAGE_SPECIFIC_CHECKS:
                    skipped = f"[SKIP] {found.name}:" in output
                    expected = not found.languages & layout.languages or found.name in layout.skipped
                    self.assertEqual(skipped, expected, found.name)

    def test_excluded_directories_are_left_out_of_the_map(self) -> None:
        excluded = {"tests/fixtures/cmake/CMakeLists.txt": "", "tests/fixtures/cmake/main.cpp": ""}
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout, excluded) as root:
                self.assert_map_matches_layout(layout, "--exclude", "./tests/fixtures/", str(root))

    def test_usage_errors(self) -> None:
        self.assertEqual(run_cli("--only", "nope", ".")[0], EXIT_USAGE)
        self.assertEqual(run_cli(str(FIXTURES / "missing"))[0], EXIT_USAGE)
        for size in ("0", "-1", "big", "nan"):
            with self.subTest(size=size), self.assertRaises(SystemExit) as raised:
                run_cli("--max-file-size", size, ".")
            self.assertEqual(raised.exception.code, EXIT_USAGE)

    def test_max_file_size_sets_the_large_file_limit(self) -> None:
        code, output, _ = run_cli("--only", "large-files", "--max-file-size", "0.5", str(FIXTURES / "bare_cpp"))
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("\n[PASS] large-files: no committed file is larger than 512 KiB\n", output)

    @requires_rich
    def test_color_always_beautifies_the_output(self) -> None:
        code, output, _ = run_cli("--color", "always", str(FIXTURES / "well_configured_cpp"))
        self.assertEqual(code, EXIT_SUCCESS, output)
        self.assertIn("\x1b[", output)
        self.assertIn(f"{len(PASSING_IN_C_CPP)} passed", output)

    def test_color_never_and_auto_when_redirected_keep_plain_text(self) -> None:
        for choice in ("never", "auto"):
            _, output, _ = run_cli("--color", choice, str(FIXTURES / "well_configured_cpp"))
            self.assertNotIn("\x1b[", output)
            self.assertIn("[PASS] coverage:", output)
            self.assertEqual(output.count("[PASS] "), len(PASSING_IN_C_CPP))

    def test_color_auto_is_used_for_a_terminal_unless_no_color_is_set(self) -> None:
        with mock.patch.object(console_view, "available", return_value=False):
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertIn("install rich", run_cli(str(FIXTURES / "well_configured_cpp"), terminal=True)[2])
            with mock.patch.dict("os.environ", {"NO_COLOR": "1"}):
                self.assertEqual(run_cli(str(FIXTURES / "well_configured_cpp"), terminal=True)[2], "")

    def test_color_without_rich_falls_back_to_plain_text_and_says_so(self) -> None:
        with mock.patch.object(console_view, "_rich", None):
            code, output, errors = run_cli("--color", "always", str(FIXTURES / "well_configured_cpp"))
        self.assertEqual(code, EXIT_SUCCESS, output)
        self.assertIn("[PASS] coverage:", output)
        self.assertIn("install rich", errors)

    def test_missing_pyyaml_is_an_error_instead_of_reduced_accuracy(self) -> None:
        with mock.patch.object(yaml_support, "_yaml", None):
            code, output, error = run_cli(str(FIXTURES / "well_configured_cpp"))
        self.assertEqual((code, output), (EXIT_USAGE, ""))
        self.assertIn("PyYAML", error)

    def test_missing_pathspec_is_an_error_instead_of_reduced_accuracy(self) -> None:
        with mock.patch.object(gitignore, "_pathspec", None):
            code, output, error = run_cli(str(FIXTURES / "well_configured_cpp"))
        self.assertEqual((code, output), (EXIT_USAGE, ""))
        self.assertIn(gitignore.MISSING_MESSAGE, error)

    def test_pyyaml_can_not_be_disabled(self) -> None:
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            main(["--no-yaml", str(FIXTURES / "well_configured_cpp")])


ROOT = Path(__file__).parent.parent
# Every output, as two runs of one commit must print it byte for byte (#613).
OUTPUTS: tuple[tuple[str, ...], ...] = (
    *(("--format", each, "--score") for each in ("text", "json", "markdown", "html")),
    ("--format", "text", "--color", "always", "--verbose", "--score"),
    ("--facts",),
    ("--answers",),
    ("--map",),
)
# The validator with its clock starting at argv[1] and moving argv[2] seconds a reading.
CLOCKED = (
    "import itertools, runpy, sys, time; clock = itertools.count(float(sys.argv.pop(1)), float(sys.argv.pop(1)));"
    " time.perf_counter = lambda: next(clock); runpy.run_module('project_validator', run_name='__main__')"
)
# A step setting several variables before its command, whose environment the facts print.
SHELL_VARIABLES = (
    "on: push\njobs:\n  vars:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n"
    + "".join(f"          {name}=1\n" for name in ("status", "budget", "zeta", "alpha", "mid", "omega"))
    + "          make check\n"
)


class DeterminismTests(unittest.TestCase):
    """Two runs of one commit print the same bytes: from different working directories and copies, with different
    clocks and hash seeds."""

    @staticmethod
    def _run(cwd: Path, project: str, arguments: tuple[str, ...], seed: str, clock: tuple[str, str]) -> str:
        environment = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT)}
        command = [sys.executable, "-c", CLOCKED, *clock, *arguments, project]
        return subprocess.run(  # noqa: S603 - this interpreter and the validator
            command, cwd=cwd, env=environment, capture_output=True, text=True, encoding="utf-8", check=False
        ).stdout

    def test_every_output_is_the_same_on_two_runs(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for directory in (first, second):
                copied = shutil.copytree(FIXTURES / "well_configured_cpp", Path(directory) / "project")
                (copied / ".github/workflows/vars.yml").write_text(SHELL_VARIABLES, encoding="utf-8")
            for arguments in OUTPUTS:
                with self.subTest(arguments=arguments):
                    inside = self._run(Path(first) / "project", ".", arguments, "1", ("0", "0.01"))
                    outside = self._run(Path(second), "project", arguments, "2", ("5", "3.7"))
                    self.assertTrue(inside)
                    self.assertEqual(inside, outside)


class EncodingTests(unittest.TestCase):
    def test_a_piped_report_is_utf8_whatever_the_code_page(self) -> None:
        """Windows CI: a pipe in cp1252 could not take the report's ✅, and the run printed nothing."""
        environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": str(ROOT)}
        command = [
            sys.executable,
            "-m",
            "project_validator",
            "--format",
            "markdown",
            str(FIXTURES / "well_configured_cpp"),
        ]
        ran = subprocess.run(command, env=environment, capture_output=True, check=False)  # noqa: S603 - this interpreter
        self.assertIn("✅", ran.stdout.decode("utf-8"))


class DependencyTests(unittest.TestCase):
    def test_pyyaml_is_a_required_dependency(self) -> None:
        pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("PyYAML>=6.0", pyproject["project"]["dependencies"])
        self.assertNotIn("yaml", pyproject["project"]["optional-dependencies"])


class ListTests(unittest.TestCase):
    def test_facts_are_printed_as_json(self) -> None:
        code, output, _ = run_cli("--facts", str(FIXTURES / "well_configured_cpp"))
        self.assertEqual(code, EXIT_SUCCESS)
        facts = json_output(output, "facts")
        self.assertIn("CiJob", {fact["kind"] for fact in facts})
        self.assertTrue(all("origin" in fact for fact in facts))

    def test_markdown_format_is_the_grid(self) -> None:
        code, output, _ = run_cli("--format", "markdown", str(FIXTURES / "well_configured_python"))
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertTrue(output.startswith("# project_validator results\n\n✅ pass"))
        # The fixture's data files (its CI configuration, pyproject.toml) are a Data column beside Python's.
        from tests.test_grid import linked

        self.assertIn(f"| {linked('coverage')} | — | ✅ coverage.py |", output)
        self.assertIn(f"| {linked('code-formatting')} | — | ✅ ruff format |", output)
        self.assertIn(f"| {linked('fuzz-testing')} | — | ✅ atheris |", output)
        self.assertIn(f"| {linked('data-wellformed')} | ✅ | — |", output)
        self.assertIn("\n## Results by ecosystem\n\n| Check | Data | Python | Python (tests only) |\n", output)
        self.assertIn("\n## Whole project\n", output)

    def test_markdown_links_files_on_github_names_each_section_and_scores_only_when_asked(self) -> None:
        github = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "abc"}
        with mock.patch.dict(os.environ, github):
            _, output, _ = run_cli("--format", "markdown", str(FIXTURES / "bare_python"))
        self.assertIn("([pyproject.toml](https://github.com/o/r/blob/abc/pyproject.toml))", output)
        self.assertIn("\n**About the project (shown, never judged)**\n", output)
        self.assertIn("\n**Notes**\n", output)
        self.assertNotIn("## Score", output)

    def test_list_as_json_is_the_check_list(self) -> None:
        code, output, _ = run_cli("--list", "--format", "json")
        self.assertEqual(code, EXIT_SUCCESS)
        matrix = {row["check"]: row["applies_to"] for row in json_output(output, "checks")}
        self.assertEqual(matrix, {found.name: list(applies_to(found)) for found in discover().checks})
        self.assertEqual(matrix["ci-present"], [])
        self.assertIn("C", matrix["ci-build-types"])
        self.assertNotIn("Python", matrix["ci-build-types"])

    def test_list_as_markdown_is_a_table(self) -> None:
        code, output, _ = run_cli("--list", "--format", "markdown")
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertTrue(output.startswith("| Check | Applies to | Passes when |\n|---|---|---|\n| `"))
        self.assertIn("| `ci-present` | every project | ", output)
        self.assertIn("| `ci-build-types` | C, C++, ", output)

    def test_support_matrix_is_printed_as_markdown(self) -> None:
        code, output, _ = run_cli("--support-matrix")
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertEqual(
            output, render(support_matrix(discover().checks))
        )  # printed with end="", so `>` writes the page as is
        self.assertTrue(output.startswith("# Support matrix\n"))

    def test_support_matrix_as_json(self) -> None:
        code, output, _ = run_cli("--support-matrix", "--format", "json")
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("C", json_output(output, "support-matrix")["ecosystems"])

    def test_support_matrix_needs_no_yaml(self) -> None:
        with mock.patch.object(yaml_support, "available", return_value=False):
            code, _, _ = run_cli("--support-matrix")
        self.assertEqual(code, EXIT_SUCCESS)
