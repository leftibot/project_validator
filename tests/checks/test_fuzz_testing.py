from __future__ import annotations

import json
import unittest

from project_validator.checks.fuzz_testing import fuzz_testing
from project_validator.core import Options, Result, Status
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.dotnet import DOTNET
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.javascript import JAVASCRIPT_ECOSYSTEM
from project_validator.ecosystems.jvm import JVM
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.ecosystems.swift import SWIFT
from project_validator.questions.fuzzing import fuzzing
from tests.support import (
    FIXTURES,
    GITHUB_WORKFLOW,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED_PYTHON,
    ci_running,
    fixture_files,
    github_job,
    make_context,
    project_facts,
    run_as,
    temp_project,
)

PYTHON_HINT = "consider adding python <fuzz target>.py"
TARGET = "tests/fuzz/fuzz_app.py"
CLUSTERFUZZLITE = "google/clusterfuzzlite/actions/run_fuzzers@v1"
# ClusterFuzzLite fuzzing Python: its `language` defaults to c++ (#890).
_STEP = {"uses": CLUSTERFUZZLITE, "with": {"language": "python"}}
PYTHON_CLUSTERFUZZLITE = {
    GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [_STEP]}}})
}
FUZZ_FILE = "import atheris\natheris.Setup([], lambda data: None)\n"


def _without_the_fuzz_step(files: dict[str, str]) -> dict[str, str]:
    workflow = files[".github/workflows/ci.yml"]
    kept = "".join(line for line in workflow.splitlines(keepends=True) if "fuzz_app.py" not in line)
    return {**files, ".github/workflows/ci.yml": kept}


class FuzzTestingTests(unittest.TestCase):
    def test_applies_to_every_language_with_a_fuzzer(self) -> None:
        self.assertIn("Python", fuzz_testing.languages)
        self.assertNotIn("PHP", fuzz_testing.languages)

    def test_the_well_configured_python_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, WELL_CONFIGURED_PYTHON, PYTHON)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by atheris",
                "corpus: committed seed corpus tests/fuzz/corpus",
                "fuzzing time of python tests/fuzz/fuzz_app.py tests/fuzz/corpus: 30 seconds",
            ),
        )

    def test_the_well_configured_cxx_project_passes_through_ctest(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_cpp"), CXX)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by CTest (fuzz_test/CMakeLists.txt): fuzz_tester_run",
                "corpus: committed seed corpus fuzz_test/corpus",
                "fuzzing time of CTest (fuzz_test/CMakeLists.txt): fuzz_tester_run: 10 seconds",
            ),
        )

    def test_the_well_configured_rust_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_rust"), RUST)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by cargo-fuzz",
                "corpus: committed seed corpus fuzz/corpus",
                "fuzzing time of cargo fuzz run parse: 30 seconds",
            ),
        )

    def test_the_well_configured_go_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_go"), GO)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by go test -fuzz",
                "corpus: seed inputs in app_test.go",
                "fuzzing time of go test: 30s",
            ),
        )

    def test_the_well_configured_jvm_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_jvm"), JVM)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by Jazzer",
                "corpus: committed seed corpus src/test/resources/com/example/AppFuzzTestInputs",
                "fuzzing time of mvn: not set",
            ),
        )

    def test_the_well_configured_javascript_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_javascript"), JAVASCRIPT_ECOSYSTEM)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by Jazzer.js",
                "corpus: committed seed corpus fuzz/corpus",
                "fuzzing time of jazzer fuzz/add.fuzz.js fuzz/corpus: 30 seconds",
            ),
        )

    def test_the_well_configured_dotnet_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_dotnet"), DOTNET)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by SharpFuzz",
                "corpus: committed seed corpus fuzz/corpus",
                "fuzzing time of libfuzzer-dotnet: 30 seconds",
            ),
        )

    def test_the_well_configured_swift_project_passes(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("well_configured_swift"), SWIFT)
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by libFuzzer",
                "corpus: committed seed corpus Fuzz/corpus",
                "fuzzing time of .build/debug/AppFuzz Fuzz/corpus: 30 seconds",
            ),
        )

    def test_the_bare_projects_fail(self) -> None:
        bare = (
            ("bare_cpp", CXX),
            ("bare_rust", RUST),
            ("bare_go", GO),
            ("bare_jvm", JVM),
            ("bare_javascript", JAVASCRIPT_ECOSYSTEM),
            ("bare_dotnet", DOTNET),
            ("bare_swift", SWIFT),
        )
        for name, ecosystem in bare:
            with self.subTest(project=name):
                files = {**fixture_files(name), **github_job("ubuntu-latest", "make")}
                self.assertEqual(run_as(self, fuzz_testing, files, ecosystem).status, Status.FAIL)

    def test_fails_without_targets(self) -> None:
        files = {**fixture_files("bare_python"), **github_job("ubuntu-latest", "pytest")}
        self.assertEqual(
            run_as(self, fuzz_testing, files, PYTHON),
            Result.failed("no fuzz targets found (atheris fuzz targets (atheris.Setup or atheris.Fuzz))", PYTHON_HINT),
        )

    def test_fails_with_only_property_based_tests(self) -> None:
        """#886: property-based tests are no fuzz targets, so the core is not met."""
        files = {**fixture_files("bare_python"), "tests/test_p.py": "from hypothesis import given\n"}
        files |= github_job("ubuntu-latest", "pytest")
        self.assertEqual(
            run_as(self, fuzz_testing, files, PYTHON),
            Result.failed("only property-based tests (tests/test_p.py); no fuzz targets", PYTHON_HINT),
        )

    def test_property_based_tests_count_in_their_own_unit(self) -> None:
        files = {
            "app/pyproject.toml": "[project]\nname = 'app'\n",
            "app/app/__init__.py": "x = 1\n",
            "app/tests/test_p.py": "from hypothesis import given\n",
            "lib/pyproject.toml": "[project]\nname = 'lib'\n",
            "lib/lib/__init__.py": "y = 1\n",
            **github_job("ubuntu-latest", "pytest"),
        }
        with temp_project(files) as root:
            result = fuzz_testing.run(make_context(root))
        messages = {place.unit: place.result.message for place in result.places}
        self.assertTrue(messages["app"].startswith("only property-based tests (app/tests/test_p.py)"), messages)
        self.assertTrue(messages["lib"].startswith("no fuzz targets found"), messages)

    def test_fails_when_targets_never_run(self) -> None:
        files = _without_the_fuzz_step(WELL_CONFIGURED_PYTHON)
        self.assertNotEqual(files, WELL_CONFIGURED_PYTHON)
        self.assertEqual(
            run_as(self, fuzz_testing, files, PYTHON),
            Result.failed(
                "fuzz targets in 1 file, but no CI configuration runs python <fuzz target>.py",
                "run python <fuzz target>.py in CI",
            ),
        )

    def test_clusterfuzzlite_counts_as_a_run(self) -> None:
        files = {**_without_the_fuzz_step(WELL_CONFIGURED_PYTHON)}
        files |= PYTHON_CLUSTERFUZZLITE
        result = run_as(self, fuzz_testing, files, PYTHON)
        # Code-change mode alone starts from an empty corpus (#557).
        self.assertEqual(
            (result.status, result.message),
            (
                Status.WARN,
                f"fuzz targets in 1 file, run by ClusterFuzzLite ({GITHUB_WORKFLOW}), but the corpus starts empty "
                "on each run",
            ),
        )

    def test_both_kinds_of_run_are_named(self) -> None:
        workflow = WELL_CONFIGURED_PYTHON[GITHUB_WORKFLOW]
        step = f"      - uses: {CLUSTERFUZZLITE}\n        with:\n          language: python\n"
        files = {**WELL_CONFIGURED_PYTHON, GITHUB_WORKFLOW: f"{workflow}{step}"}
        result = run_as(self, fuzz_testing, files, PYTHON)
        self.assertEqual(
            (result.status, result.message),
            (Status.PASS, f"fuzz targets in 1 file, run by atheris and ClusterFuzzLite ({GITHUB_WORKFLOW})"),
        )

    def test_a_fuzzer_running_without_recognised_targets_fails(self) -> None:
        """#886: none read, so none run; targets that may exist unread are UNKNOWN instead."""
        files = {**fixture_files("bare_python"), **PYTHON_CLUSTERFUZZLITE}
        result = run_as(self, fuzz_testing, files, PYTHON)
        self.assertEqual((result.status, result.causes), (Status.FAIL, ()))
        self.assertIn("no fuzz targets were recognised", result.message)
        [hint] = result.details
        self.assertTrue(hint.startswith("consider adding a fuzz target (atheris"), hint)

    def test_without_a_run_or_targets_the_hint_says_how_to_run_a_fuzzer(self) -> None:
        result = run_as(self, fuzz_testing, fixture_files("bare_python"), PYTHON)
        self.assertEqual(result.status, Status.FAIL)
        [hint] = result.details
        self.assertTrue(hint.startswith("consider adding python"), hint)

    def test_php_is_skipped(self) -> None:
        self.assertEqual(fuzz_testing.run(make_context(FIXTURES / "well_configured_php")).status, Status.SKIP)

    def test_unknown_is_an_error_unless_allowed(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            files = {**fixture_files("bare_python"), TARGET: FUZZ_FILE, **ci_running(provider, "make")}
            with self.subTest(ci=provider):
                result = run_as(self, fuzz_testing, files, PYTHON)
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertEqual(
                    result.message,
                    "whether CI runs the fuzz targets is unknown: some of what it runs could not be read",
                )
                allowed = run_as(self, fuzz_testing, files, PYTHON, options=Options(allow_unknown=True))
                self.assertEqual(allowed.status, Status.FAIL)


def _fuzz_workflow(on: str, *lines: str) -> dict[str, str]:
    """`files` of `_without_the_fuzz_step(WELL_CONFIGURED_PYTHON)`, CI running ClusterFuzzLite on Python on `on`."""
    step = "\n".join(
        ("      - uses: google/clusterfuzzlite/actions/run_fuzzers@v1", *(f"        {line}" for line in lines))
    )
    workflow = f"on: {on}\njobs:\n  fuzz:\n    runs-on: ubuntu-latest\n    steps:\n{step}\n"
    return {**_without_the_fuzz_step(WELL_CONFIGURED_PYTHON), GITHUB_WORKFLOW: workflow}


class FuzzingActionReachTests(unittest.TestCase):
    """A ClusterFuzzLite or CIFuzz step counts only where it can fail CI and for the language it fuzzes (#890)."""

    def test_one_that_cannot_fail_ci_is_named_and_fails(self) -> None:
        cases = (
            ("pull_request", ("continue-on-error: true", "with:", "  language: python"), "cant-fail"),
            ("workflow_dispatch", ("with:", "  language: python"), "by-hand"),
        )
        found = [run_as(self, fuzz_testing, _fuzz_workflow(on, *lines), PYTHON) for on, lines, _cause in cases]
        self.assertEqual(
            [(result.status, result.causes) for result in found], [(Status.FAIL, (cause,)) for *_rest, cause in cases]
        )
        named = [any("ClusterFuzzLite" in detail for detail in result.details) for result in found]
        self.assertEqual(named, [True, True])

    def test_a_schedule_counts_fully(self) -> None:
        files = _fuzz_workflow("\n  schedule:\n    - cron: '0 0 * * *'", "with:", "  language: python")
        result = run_as(self, fuzz_testing, files, PYTHON)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("run by ClusterFuzzLite", result.message)

    def test_it_fuzzes_only_its_language(self) -> None:
        """ClusterFuzzLite's `language` defaults to c++: a Python project's targets are not its."""
        found = [
            run_as(self, fuzz_testing, _fuzz_workflow("pull_request", *lines), PYTHON).message
            for lines in (
                (),
                ("with:", "  language: c++"),
                ("with:", "  language: fortran"),
                ("with:", "  language: python"),
            )
        ]
        self.assertEqual(["run by ClusterFuzzLite" in message for message in found], [False, False, False, True])

    def test_a_language_not_read_is_unknown_naming_it(self) -> None:
        """`language: ${{ inputs.lang }}` may name the targets' language: unknown, unless allowed (#890)."""
        files = _fuzz_workflow("pull_request", "with:", "  language: ${{ inputs.lang }}")
        result = run_as(self, fuzz_testing, files, PYTHON)
        self.assertEqual(result.status, Status.UNKNOWN)
        reason = f"ClusterFuzzLite ({GITHUB_WORKFLOW}): its language input ${{{{ inputs.lang }}}} is not read"
        self.assertEqual([detail for detail in result.details if "is not read" in detail], [f"not read: {reason}"])
        allowed = run_as(self, fuzz_testing, files, PYTHON, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.FAIL)

    def test_with_no_target_a_step_whose_language_is_not_read_is_named(self) -> None:
        step = {"uses": CLUSTERFUZZLITE, "with": {"language": "${{ inputs.lang }}"}}
        workflow = {"jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        files = {**fixture_files("bare_python"), GITHUB_WORKFLOW: json.dumps(workflow)}
        reason = f"ClusterFuzzLite ({GITHUB_WORKFLOW}): its language input ${{{{ inputs.lang }}}} is not read"
        found = [
            run_as(self, fuzz_testing, each, PYTHON)
            for each in (files, {**files, "tests/test_p.py": "from hypothesis import given\n"})
        ]
        self.assertEqual([(result.status, result.details[-1]) for result in found], [(Status.FAIL, reason)] * 2)

    def test_a_step_without_a_language_fuzzes_c_and_c_plus_plus(self) -> None:
        workflow = {"jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": [{"uses": CLUSTERFUZZLITE}]}}}
        found = []
        for fixture, language in (("bare_c", "C"), ("bare_cpp", "C++"), ("bare_python", "Python")):
            facts = project_facts({**fixture_files(fixture), GITHUB_WORKFLOW: json.dumps(workflow)})
            found.append([answer.other_runs for answer in fuzzing(language, facts).units])
        runs = (f"ClusterFuzzLite ({GITHUB_WORKFLOW})",)
        self.assertEqual(found, [[runs], [runs], [()]])

    def test_a_language_no_fuzzer_runs_is_skipped_saying_nothing_of_the_step(self) -> None:
        step = {"uses": CLUSTERFUZZLITE, "with": {"language": "${{ inputs.lang }}"}}
        workflow = {"jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        files = {**fixture_files("well_configured_php"), GITHUB_WORKFLOW: json.dumps(workflow)}
        with temp_project(files) as root:
            result = fuzz_testing.run(make_context(root))
        self.assertEqual((result.status, result.details), (Status.SKIP, ()))
