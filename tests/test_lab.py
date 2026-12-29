"""hapi's test runner, @hapi/lab: it runs the tests, measures coverage (`-t` fails below a threshold), lints with
ESLint (`-L`, failing on warnings by default) and type checks the TypeScript definitions (`-Y`)."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.compiler_warnings import compiler_warnings
from emptyproof.checks.coverage import coverage
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.checks.tests_run import tests_run
from emptyproof.checks.type_checking import type_checking
from emptyproof.checks.warnings_as_errors import warnings_as_errors
from emptyproof.core import Check, Status
from tests.support import checked_with_steps

_FILES = {
    "lib/index.js": "exports.one = () => 1;\n",
    "lib/index.d.ts": "export function one(): number;\n",
    "test/index.js": "const Lab = require('@hapi/lab');\n",
    "test/index.ts": "import { one } from '..';\n",
    ".eslintrc.js": "module.exports = {};\n",
    "tsconfig.json": "{}",
}


def _status(check: Check, test: str, language: str = "JavaScript") -> Status | None:
    files = {**_FILES, "package.json": json.dumps({"name": "app", "scripts": {"test": test}})}
    result = checked_with_steps(check, files, "npm test")
    return next((place.result.status for place in result.places if place.ecosystem == language), None)


class LabTests(unittest.TestCase):
    def test_lab_runs_the_tests(self) -> None:
        self.assertEqual(_status(tests_run, "lab"), Status.PASS)

    def test_a_threshold_enforces_line_coverage(self) -> None:
        """`-t` enforces lines while lab measures branches too: enforced, but weaker than the bar."""
        self.assertEqual(_status(coverage, "lab -t 100"), Status.WARN)
        self.assertNotEqual(_status(coverage, "lab"), Status.PASS)

    def test_lint_runs_eslint_failing_on_warnings(self) -> None:
        self.assertEqual(_status(static_analysis, "lab -L"), Status.PASS)
        self.assertEqual(_status(warnings_as_errors, "lab -a @hapi/code -L"), Status.PASS)
        self.assertNotEqual(_status(warnings_as_errors, "lab -L -N 3"), Status.PASS)

    def test_lab_s_default_lint_configuration_reaches_only_javascript(self) -> None:
        self.assertNotEqual(_status(static_analysis, "lab -L", "TypeScript"), Status.PASS)
        self.assertEqual(_status(static_analysis, "lab -L --typescript", "TypeScript"), Status.PASS)

    def test_lint_practices_hold_only_where_eslint_reaches(self) -> None:
        """hapi: `lab -L` lints only JavaScript under lab's default configuration, so its TypeScript has no linter and
        no lint warning fails CI (ground-truth rule, 2026-12-07: practice checks by reach)."""
        for check in (compiler_warnings, warnings_as_errors):
            with self.subTest(check=check.name):
                self.assertEqual(_status(check, "lab -L"), Status.PASS)
                self.assertEqual(_status(check, "lab -L", "TypeScript"), Status.FAIL)
                self.assertEqual(_status(check, "lab -L --typescript", "TypeScript"), Status.PASS)

    def test_types_type_checks_the_definitions(self) -> None:
        self.assertNotEqual(_status(type_checking, "lab", "TypeScript"), Status.PASS)
        self.assertEqual(_status(type_checking, "lab -Y", "TypeScript"), Status.PASS)  # always strict


if __name__ == "__main__":
    unittest.main()
