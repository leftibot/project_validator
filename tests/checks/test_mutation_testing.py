from __future__ import annotations

import unittest

from project_validator.checks.mutation_testing import mutation_testing
from project_validator.core import Options, Result, Status
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.dotnet import DOTNET
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.javascript import JAVASCRIPT_ECOSYSTEM
from project_validator.ecosystems.jvm import JVM
from project_validator.ecosystems.php import PHP
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.ruby import RUBY
from project_validator.ecosystems.rust import RUST
from project_validator.ecosystems.swift import SWIFT
from tests.support import (
    FIXTURES,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    WELL_CONFIGURED_DOTNET,
    WELL_CONFIGURED_GO,
    WELL_CONFIGURED_JAVASCRIPT,
    WELL_CONFIGURED_JVM,
    WELL_CONFIGURED_PHP,
    WELL_CONFIGURED_PYTHON,
    WELL_CONFIGURED_RUBY,
    WELL_CONFIGURED_RUST,
    WELL_CONFIGURED_SWIFT,
    ci_running,
    fixture_files,
    github_job,
    make_context,
    run_as,
)

PYTHON_HINT = "consider running mutmut run, cosmic-ray exec or mutatest in CI"
BARE_PYTHON_WITH_CI = {**fixture_files("bare_python"), **github_job("ubuntu-latest", "pytest")}


# Kept between pushes, a pull request's results need its head commit: the merge commit CI checks out is replaced.
KEEPING = (
    "; to keep the results between pushes, record the pull request's head commit with them, not the merge commit CI "
    "checks out, which each push replaces"
)


class MutationTestingTests(unittest.TestCase):
    def _run(self, files: dict[str, str], options: Options | None = None) -> Result:
        return run_as(self, mutation_testing, files, PYTHON, options=options)

    def test_applies_to_every_language_with_a_tool(self) -> None:
        self.assertIn("Python", mutation_testing.languages)
        self.assertNotIn("Fortran", mutation_testing.languages)

    def test_the_well_configured_python_project_passes(self) -> None:
        expected = Result.passed(
            "mutmut (pyproject.toml) runs",
            "consider running it on the pull request's changes only: mutmut run <module>.* for the changed modules"
            + KEEPING,
        )
        self.assertEqual(self._run(WELL_CONFIGURED_PYTHON), expected)

    def test_the_well_configured_compiled_and_scripted_projects_pass(self) -> None:
        cases = (
            (CXX, WELL_CONFIGURED, "Mull runs"),
            (
                RUST,
                WELL_CONFIGURED_RUST,
                "cargo-mutants (.cargo/mutants.toml) runs; on the pull request's changes only (bonus)",
            ),
            (GO, WELL_CONFIGURED_GO, "gremlins runs; on the pull request's changes only (bonus)"),
            (
                JAVASCRIPT_ECOSYSTEM,
                WELL_CONFIGURED_JAVASCRIPT,
                "StrykerJS (stryker.config.json) runs; on the pull request's changes only (bonus)",
            ),
            (
                DOTNET,
                WELL_CONFIGURED_DOTNET,
                "Stryker.NET (stryker-config.json) runs; on the pull request's changes only (bonus)",
            ),
            (PHP, WELL_CONFIGURED_PHP, "Infection (infection.json5) runs; on the pull request's changes only (bonus)"),
            (RUBY, WELL_CONFIGURED_RUBY, "mutant (.mutant.yml) runs; on the pull request's changes only (bonus)"),
            (SWIFT, WELL_CONFIGURED_SWIFT, "Muter (muter.conf.yml) runs"),
        )
        for ecosystem, files, message in cases:
            with self.subTest(ecosystem=ecosystem.label):
                self.assertEqual(run_as(self, mutation_testing, files, ecosystem), Result.passed(message))

    def test_pit_wired_into_verify_passes_without_the_bonus(self) -> None:
        expected = Result.passed(
            "PIT (pom.xml) runs",
            "consider running it on the pull request's changes only: pitest:scmMutationCoverage" + KEEPING,
        )
        self.assertEqual(run_as(self, mutation_testing, WELL_CONFIGURED_JVM, JVM), expected)

    def test_an_incremental_run_passes_with_the_bonus(self) -> None:
        steps = ("mutmut run 'app.*'", 'test -z "$(mutmut results)"')
        files = {**WELL_CONFIGURED_PYTHON, **github_job("ubuntu-latest", *steps)}
        expected = Result.passed("mutmut (pyproject.toml) runs; on the pull request's changes only (bonus)")
        self.assertEqual(self._run(files), expected)

    def test_fails_when_nothing_runs(self) -> None:
        self.assertEqual(self._run(BARE_PYTHON_WITH_CI), Result.failed("no mutation testing runs", PYTHON_HINT))

    def test_fails_when_configured_but_not_run(self) -> None:
        pyproject = "[project]\nname='a'\n[tool.mutmut]\nsource_paths=['src']\n"
        expected = Result.failed("mutmut is configured (pyproject.toml) but does not run", PYTHON_HINT)
        self.assertEqual(self._run({**BARE_PYTHON_WITH_CI, "pyproject.toml": pyproject}), expected)

    def test_a_tool_that_no_step_runs_fails_in_every_profile(self) -> None:
        workflow = ".github/workflows/ci.yml"
        cases = (
            (PYTHON, WELL_CONFIGURED_PYTHON, "mutmut run", "mutmut"),
            (CXX, WELL_CONFIGURED, "mull-runner", None),
            (RUST, WELL_CONFIGURED_RUST, "cargo mutants", "cargo-mutants"),
            (GO, WELL_CONFIGURED_GO, "gremlins", None),
            (JAVASCRIPT_ECOSYSTEM, WELL_CONFIGURED_JAVASCRIPT, "stryker run", "StrykerJS"),
            (DOTNET, WELL_CONFIGURED_DOTNET, "dotnet stryker", "Stryker.NET"),
            (PHP, WELL_CONFIGURED_PHP, "infection", "Infection"),
            (RUBY, WELL_CONFIGURED_RUBY, "mutant run", "mutant"),
            (SWIFT, WELL_CONFIGURED_SWIFT, "muter --format", "Muter"),
        )
        for ecosystem, files, marker, tool in cases:
            with self.subTest(ecosystem=ecosystem.label):
                lines = files[workflow].splitlines()
                kept = [line for line in lines if marker not in line]
                self.assertEqual(len(kept), len(lines) - 1)
                result = run_as(self, mutation_testing, {**files, workflow: "\n".join(kept) + "\n"}, ecosystem)
                self._assert_idle(result, tool)
        pom = WELL_CONFIGURED_JVM["pom.xml"]
        start = pom.index("      <plugin>\n        <groupId>org.pitest")
        end = pom.index("      </plugin>\n", start) + len("      </plugin>\n")
        result = run_as(self, mutation_testing, {**WELL_CONFIGURED_JVM, "pom.xml": pom[:start] + pom[end:]}, JVM)
        self._assert_idle(result, None)

    def _assert_idle(self, result: Result, tool: str | None) -> None:
        self.assertEqual(result.status, Status.FAIL)
        if tool is None:
            self.assertEqual(result.message, "no mutation testing runs")
        else:
            self.assertTrue(result.message.startswith(f"{tool} is configured ("), result.message)
            self.assertTrue(result.message.endswith("but does not run"), result.message)

    def test_fortran_is_skipped(self) -> None:
        result = mutation_testing.run(make_context(FIXTURES / "well_configured_fortran"))
        self.assertEqual(result.status, Status.SKIP)

    def test_unknown_is_an_error_unless_allowed(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            with self.subTest(ci=provider):
                files = {**fixture_files("bare_python"), **ci_running(provider, "pytest")}
                self.assertEqual(self._run(files).status, Status.UNKNOWN)
                self.assertEqual(self._run(files, Options(allow_unknown=True)).status, Status.FAIL)
