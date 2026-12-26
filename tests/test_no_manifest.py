"""A language that declares no dependencies has none to audit and none installed to ignore (#722)."""

from __future__ import annotations

import unittest

from project_validator.checks.dependency_audit import dependency_audit
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.core import Result, Status
from project_validator.policy.audit import judge_audit
from project_validator.questions.audit import dependency_audit as dependency_audit_answers
from tests.support import ci, make_context, run_check, said, temp_project

# The issue's project: C++ built with CMake, and a script each in PHP, Ruby and JavaScript with no manifest.
SCRIPTS = {
    "CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\nadd_executable(app src/main.cpp)\n",
    "src/main.cpp": "int main() { return 0; }\n",
    "contrib/highlight.php": "<?php\necho 'x';\n",
    "contrib/check.rb": "puts 'x'\n",
    "contrib/page.js": "console.log('x');\n",
    ".gitignore": "/build\n",
    **ci("cmake -S . -B build", "cmake --build build"),
}
MANIFESTS = {
    "composer.json": '{"require": {"monolog/monolog": "^3.0"}}\n',
    "Gemfile": 'source "https://rubygems.org"\ngem "rake"\n',
    "package.json": '{"name": "app", "dependencies": {"left-pad": "1.3.0"}}\n',
}
AUDITS = ("composer audit", "bundle audit check --update", "npm audit")
LANGUAGES = ("PHP", "Ruby", "JavaScript")  # each manifest's: the scripts are of several, so results name it (#738)
INSTALLED = ("vendor", "the installed gems", "node_modules")


class NoManifestTests(unittest.TestCase):
    def test_a_language_declaring_no_dependencies_has_none_to_audit(self) -> None:
        result = run_check(dependency_audit, SCRIPTS)
        self.assertEqual(result.status, Status.SKIP, said(result))
        self.assertEqual(
            # C++ too: its dependencies are audited where Conan declares them (#734).
            result.message,
            "C++, JavaScript, PHP and Ruby: no dependencies are declared, so there are none to audit",
        )

    def test_a_language_declaring_dependencies_is_asked_for_an_audit_alone(self) -> None:
        for manifest, audit, language in zip(MANIFESTS, AUDITS, LANGUAGES, strict=True):
            with self.subTest(manifest=manifest):
                result = run_check(dependency_audit, {**SCRIPTS, manifest: MANIFESTS[manifest]})
                self.assertEqual(result.status, Status.FAIL, said(result))
                self.assertEqual(result.message, f"{language}: no dependency vulnerability audit found in what CI runs")
                self.assertEqual(
                    [detail.partition(",")[0] for detail in result.details],
                    [f"{language}: consider running in CI: {audit}"],
                )

    def test_the_answer_says_where_nothing_is_declared(self) -> None:
        declared = {**SCRIPTS, "composer.json": MANIFESTS["composer.json"]}
        for files, said_so in ((SCRIPTS, True), (declared, None)):
            with self.subTest(said_so=said_so), temp_project(files) as root:
                found = dependency_audit_answers("PHP", make_context(root).facts)
                [answer] = found.units
                self.assertEqual((found.language, answer.language), ("PHP", "PHP"))
                self.assertEqual(answer.as_dict().get("none_declared"), said_so)

    def test_a_language_no_tool_audits_keeps_that_reason(self) -> None:
        with temp_project({"R/stats.R": "f <- function(x) x\n"}) as root:
            [answer] = dependency_audit_answers("R", make_context(root).facts).units
        self.assertNotIn("none_declared", answer.as_dict())
        self.assertEqual(
            judge_audit(answer, allow_unknown=False), Result.skipped("no known tool audits the dependencies of R")
        )

    def test_the_answer_for_named_auxiliary_code_is_about_that_code_s_manifest(self) -> None:
        # Python is only in the docs here: named as auxiliary, the answer is theirs, and their manifest declares one.
        files = {**SCRIPTS, "docs/conf.py": "project = 'app'\n", "docs/requirements.txt": "sphinx==8.1.3\n"}
        with temp_project(files) as root:
            found = dependency_audit_answers("Python", make_context(root, auxiliary=("docs",)).facts)
        self.assertEqual(dict(found.auxiliary), {".": ("docs",)})
        [answer] = found.units
        self.assertEqual((answer.unit, answer.auxiliary), (".", ("docs",)))
        self.assertNotIn("none_declared", answer.as_dict())

    def test_a_manifest_that_cannot_be_read_may_declare_some(self) -> None:
        files = {**SCRIPTS, "src/app.py": "print('x')\n", "pyproject.toml": "[project\n"}
        result = run_check(dependency_audit, files)
        self.assertEqual(result.status, Status.FAIL, said(result))
        self.assertEqual(result.message, "Python: no dependency vulnerability audit found in what CI runs")

    def test_nothing_is_installed_to_ignore_where_no_dependencies_are_declared(self) -> None:
        result = run_check(vcs_ignore, SCRIPTS)
        self.assertEqual(result.status, Status.PASS, said(result))
        self.assertEqual(result.message, "C++: .gitignore ignores /build")

    def test_what_a_manifest_installs_is_to_be_ignored(self) -> None:
        for manifest, installed in zip(MANIFESTS, INSTALLED, strict=True):
            with self.subTest(manifest=manifest):
                result = run_check(vcs_ignore, {**SCRIPTS, manifest: MANIFESTS[manifest]})
                self.assertEqual(result.status, Status.WARN, said(result))
                self.assertIn(f".gitignore does not ignore {installed}", said(result))
                self.assertEqual([name for name in INSTALLED if f"does not ignore {name}" in said(result)], [installed])
