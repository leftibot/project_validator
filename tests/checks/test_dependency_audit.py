from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from typing import ClassVar

from project_validator.checks.dependency_audit import dependency_audit
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import Ecosystem
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts
from project_validator.facts.audit import AUDIT, RUNS
from project_validator.policy.audit import judge_audit
from project_validator.questions.audit import audit_answer
from project_validator.questions.tooling import tool_answer
from tests.support import (
    CI_FILES,
    GITHUB_WORKFLOW,
    OUTSIDE_TRIGGER,
    WELL_CONFIGURED_PYTHON,
    ci_running,
    github_job,
    make_context,
    run_as,
    temp_project,
)

ECOSYSTEMS = (PYTHON, RUST, GO)
# A dependency declared in each: a project declaring none has none to audit (upstream #722).
DECLARED = {
    PYTHON: {"requirements.txt": "requests==2.32.3\n"},
    RUST: {"Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n\n[dependencies]\nserde = "1"\n'},
    GO: {"go.mod": "module example.com/app\n\ngo 1.22\n\nrequire golang.org/x/text v0.14.0\n"},
}


def _steps(*steps: Mapping[str, object]) -> dict[str, str]:
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"audit": {"runs-on": "ubuntu-latest", "steps": list(steps)}}})}


class DependencyAuditTests(unittest.TestCase):
    def _run(self, ecosystem: Ecosystem, files: dict[str, str], options: Options | None = None) -> Result:
        return run_as(self, dependency_audit, {**DECLARED[ecosystem], **files}, ecosystem, options=options)

    def test_declares_the_languages_it_judges(self) -> None:
        # Profiles and plugins add languages, so only stable ones are pinned.
        self.assertLessEqual({"Python", "Rust", "Go"}, dependency_audit.languages)
        # C and C++: osv-scanner and trivy read Conan's lock file (#734); Objective-C's dependencies none reads.
        self.assertLessEqual({"C", "C++"}, dependency_audit.languages)
        self.assertNotIn("Objective-C", dependency_audit.languages)

    def test_each_ecosystems_auditor_counts(self) -> None:
        auditors = {
            PYTHON: {
                "pip-audit": {"run": "pip-audit -r requirements.txt"},
                "pip-audit action": {"uses": "pypa/gh-action-pip-audit@v1"},
                "safety": {"run": "safety scan"},
            },
            RUST: {
                "cargo audit": {"run": "cargo audit"},
                "audit action": {"uses": "rustsec/audit-check@v2"},
                "cargo deny": {"run": "cargo deny check"},
                "cargo deny advisories": {"run": "cargo deny --all-features check advisories"},
                "cargo deny action": {"uses": "EmbarkStudios/cargo-deny-action@v2"},
            },
            GO: {
                "govulncheck": {"run": "govulncheck ./..."},
                "pinned govulncheck": {"run": "go run golang.org/x/vuln/cmd/govulncheck@latest ./..."},
                "govulncheck action": {"uses": "golang/govulncheck-action@v1"},
            },
        }
        for ecosystem, commands in auditors.items():
            for name, command in commands.items():
                with self.subTest(ecosystem=ecosystem.label, tool=name):
                    result = self._run(ecosystem, _steps(command))
                    self.assertEqual(result.status, Status.PASS)

    def test_multi_ecosystem_scanners_count_for_every_ecosystem(self) -> None:
        steps = (
            {"run": "osv-scanner scan source -r ."},
            {"run": "trivy fs ."},
            {"run": "snyk test --all-projects"},
            {"uses": "google/osv-scanner-action/osv-scanner-action@v2"},
            {"uses": "aquasecurity/trivy-action@0.30.0", "with": {"scan-type": "fs"}},
            {"uses": "snyk/actions/python@v1"},
        )
        for step in steps:
            for ecosystem in ECOSYSTEMS:
                with self.subTest(step=step, ecosystem=ecosystem.label):
                    self.assertEqual(self._run(ecosystem, _steps(step)).status, Status.PASS)
        # trivy's action scans an image unless told to scan the file system.
        image = _steps({"uses": "aquasecurity/trivy-action@0.30.0", "with": {"image-ref": "app:latest"}})
        self.assertEqual(self._run(PYTHON, image).status, Status.FAIL)

    def test_dependency_review_fails_a_pull_request_that_adds_a_vulnerable_dependency(self) -> None:
        # `fail-on-severity: high` (upstream #486); it fails on any severity by default and only warns with
        # `warn-only`.
        review = "actions/dependency-review-action@v5"
        for step in ({"uses": review, "with": {"fail-on-severity": "high"}}, {"uses": review}):
            for ecosystem in ECOSYSTEMS:
                with self.subTest(step=step, ecosystem=ecosystem.label):
                    self.assertEqual(self._run(ecosystem, _steps(step)).status, Status.PASS)
        warn_only = self._run(PYTHON, _steps({"uses": review, "with": {"warn-only": "true"}}))
        self.assertEqual(warn_only.status, Status.FAIL)

    def test_auditing_in_any_ci_counts(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(GO, ci_running(provider, "govulncheck ./..."))
                if provider in OUTSIDE_TRIGGER:
                    self.assertEqual(result.status, Status.UNKNOWN, result)
                    allowed = self._run(GO, ci_running(provider, "govulncheck ./..."), Options(allow_unknown=True))
                    self.assertEqual(allowed.status, Status.FAIL, allowed)
                else:
                    self.assertEqual(result, Result.passed("CI audits the dependencies with govulncheck"))

    def test_fails_without_an_audit(self) -> None:
        for ecosystem in ECOSYSTEMS:
            with self.subTest(ecosystem=ecosystem.label):
                result = self._run(ecosystem, github_job("ubuntu-latest", "echo no audit"))
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual(result.message, "no dependency vulnerability audit found in what CI runs")

    def test_cargo_deny_without_its_advisories_check_does_not_count(self) -> None:
        for command in ("cargo deny check bans", "cargo-deny check licenses sources"):
            with self.subTest(command):
                result = self._run(RUST, github_job("ubuntu-latest", command))
                self.assertEqual(result.status, Status.FAIL)

    def test_another_ecosystems_auditor_does_not_count(self) -> None:
        self.assertEqual(self._run(RUST, github_job("ubuntu-latest", "pip-audit")).status, Status.FAIL)

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = self._run(PYTHON, dict(WELL_CONFIGURED_PYTHON))
        self.assertEqual(result, Result.passed("CI audits the dependencies with pip-audit"))


class ConanAuditTests(unittest.TestCase):
    """seasocks (#734): C and C++ are asked where Conan declares dependencies; FetchContent alone no auditor reads."""

    CMAKE: ClassVar[dict[str, str]] = {
        "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(a CXX)\nadd_executable(a a.cpp)\n",
        "a.cpp": "int main() { return 0; }\n",
    }
    CONAN: ClassVar[dict[str, str]] = {"conanfile.txt": "[requires]\nzlib/1.3\n", "conan.lock": "{}\n"}

    def _status(self, files: dict[str, str], *steps: str) -> Result:
        with temp_project({**self.CMAKE, **files, **github_job("ubuntu-latest", "cmake -B build", *steps)}) as root:
            return dependency_audit.run(make_context(root))

    def test_conan_dependencies_are_audited_by_osv_scanner_or_trivy(self) -> None:
        for audit in ("osv-scanner -r .", "trivy fs ."):
            with self.subTest(audit=audit):
                self.assertEqual(self._status(self.CONAN, audit).status, Status.PASS)
        self.assertEqual(self._status(self.CONAN).status, Status.FAIL)

    def test_without_conan_lock_the_auditors_read_nothing(self) -> None:
        """osv-scanner and trivy read conan.lock, not the recipe: without it CI audits nothing (#734)."""
        recipe = {"conanfile.txt": self.CONAN["conanfile.txt"]}
        found = self._status(recipe, "osv-scanner -r .")
        self.assertEqual(found.status, Status.FAIL, found)
        self.assertIn("commit conan.lock (`conan lock create`): the auditors read it, not conanfile.txt", found.details)
        self.assertEqual(found.message, "no auditor CI runs reads what Conan declares")

    def test_a_lock_file_beside_its_recipe_in_a_folder_is_read(self) -> None:
        files = {f"app/{name}": text for name, text in {**self.CMAKE, **self.CONAN}.items()}
        with temp_project(
            {**files, **github_job("ubuntu-latest", "cmake -S app -B build", "osv-scanner -r .")}
        ) as root:
            self.assertEqual(dependency_audit.run(make_context(root)).status, Status.PASS)

    def test_dependencies_only_fetchcontent_declares_no_auditor_reads(self) -> None:
        fetched = "include(FetchContent)\nFetchContent_Declare(fmt GIT_REPOSITORY https://github.com/fmtlib/fmt)\n"
        found = self._status({"CMakeLists.txt": self.CMAKE["CMakeLists.txt"] + fetched})
        self.assertEqual(
            (found.status, found.message),
            (Status.SKIP, "dependencies are declared only with FetchContent, which no known auditor reads"),
        )


class AnswerTests(unittest.TestCase):
    def test_a_language_no_known_auditor_handles_is_skipped(self) -> None:
        answer = audit_answer(tool_answer(AUDIT, RUNS, "Lang", Facts(()), ()), Facts(()))
        self.assertEqual(
            judge_audit(answer, allow_unknown=False), Result.skipped("no known tool audits the dependencies of Lang")
        )
