"""A step that can't fail (upstream #479, #477): every check reads it as nothing in effect (FAIL), naming why.

A step can't fail when its exit status is thrown away (`|| true`) or the tool is told never to fail (`--exit-zero`)."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.ci_lint import ci_lint
from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.copy_paste_detection import copy_paste_detection
from emptyproof.checks.secret_scanning import secret_scanning
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.core import Check, Result, Status
from emptyproof.plugins import discover
from tests.support import GITHUB_WORKFLOW, make_context, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app/__init__.py": "x = 1\n"}
GO = {"go.mod": "module shop\n", "main.go": "package main\n"}
SHELL = {"bin/shop.sh": "#!/bin/sh\necho shop\n"}
SWIFT = {"Package.swift": "// swift-tools-version:5.9\nimport PackageDescription\n", "Sources/Shop/Shop.swift": ""}


def _check(name: str) -> Check:
    return next(found for found in discover().checks if found.name == name)


def _workflow(line: str) -> dict[str, str]:
    job = {"runs-on": "ubuntu-latest", "steps": [{"run": line}]}
    return {GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": {"check": job}})}


def _result(check: Check, files: dict[str, str], line: str) -> Result:
    with temp_project({**files, **_workflow(line)}) as root:
        return check.run(make_context(root))


# (check, the project, the step that can't fail, why it can't)
CASES = (
    (static_analysis, PYTHON, "ruff check . || true", "|| true"),
    (static_analysis, PYTHON, "pylint --exit-zero src", "--exit-zero"),
    (code_formatting, GO, 'test -z "$(gofmt -l .)" || true', "|| true"),
    (static_analysis, SHELL, "shellcheck bin/shop.sh || true", "|| true"),
    (_check("warnings-as-errors"), SWIFT, "swift build -Xswiftc -warnings-as-errors || true", "|| true"),
    (secret_scanning, PYTHON, "gitleaks detect || echo ok", "|| echo ok"),
    (copy_paste_detection, PYTHON, "npx jscpd --threshold 5 . || true", "|| true"),
    (ci_lint, PYTHON, "actionlint || true", "|| true"),
)


class NotEnforcedTests(unittest.TestCase):
    def test_every_check_fails_a_step_that_can_t_fail(self) -> None:
        for check, files, line, why in CASES:
            with self.subTest(check=check.name, line=line):
                result = _result(check, files, line)
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertTrue(any("cannot fail" in detail and why in detail for detail in result.details), result)

    def test_the_same_step_that_can_fail_is_in_place(self) -> None:
        for check, files, line, why in CASES:
            enforced = line.replace(f" {why}", "").replace(f"{why} ", "")
            with self.subTest(check=check.name, line=enforced):
                self.assertEqual(_result(check, files, enforced).status, Status.PASS)


class BaselineTests(unittest.TestCase):
    def test_writing_a_baseline_is_not_running_the_gate(self) -> None:
        """`phpstan analyse --generate-baseline` records findings as accepted (upstream #477, whoops)."""
        php = {"composer.json": '{"name": "shop/shop"}', "src/Shop.php": "<?php\n"}
        result = _result(static_analysis, php, "vendor/bin/phpstan analyse --level=max --generate-baseline")
        self.assertEqual(result.status, Status.FAIL, result)
        why = "it only writes a baseline of what it finds"
        self.assertIn(f"PHPStan runs in CI but checks nothing ({why})", result.details)


if __name__ == "__main__":
    unittest.main()
