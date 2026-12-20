"""Runs only when a pull request is labelled: before merge, but only where someone labels, so they warn, and the
ledger says so. A label every pull request gets automatically gates."""

from __future__ import annotations

import json
import unittest

from project_validator.analysis import analyse
from project_validator.checks.tests_run import tests_run
from project_validator.core import Status
from project_validator.plugins import discover
from project_validator.runner import run_check
from tests.support import make_context, temp_project

_PROJECT = {
    "pyproject.toml": "[project]\nname = 'x'\n",
    "src/x/__init__.py": "",
    "tests/test_x.py": "def test_x():\n    assert True\n",
}


def _labelled(label: str = "gpu") -> dict[str, str]:
    job = {
        "if": f"contains(github.event.pull_request.labels.*.name, '{label}')",
        "runs-on": "ubuntu-latest",
        "steps": [{"run": "pytest"}],
    }
    workflow = {"on": {"pull_request": {"types": ["labeled"]}}, "jobs": {"gpu": job}}
    return {".github/workflows/gpu.yml": json.dumps(workflow)}


def _labeller(label: str, path: str) -> dict[str, str]:
    step = {"uses": "actions-ecosystem/action-add-labels@v1", "with": {"labels": label}}
    workflow = {"on": "schedule", "jobs": {"bump": {"runs-on": "ubuntu-latest", "steps": [step]}}}
    return {path: json.dumps(workflow)}


class LabelledRunTests(unittest.TestCase):
    def test_a_labelled_run_warns_and_says_why(self) -> None:
        with temp_project({**_PROJECT, **_labelled()}) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("runs only when a pull request is labelled 'gpu', so it warns", result.message)
        self.assertIn("run it on every pull request", " ".join(map(str, result.details)))

    def test_the_ledger_counts_it_as_label_only(self) -> None:
        with temp_project({**_PROJECT, **_labelled()}) as root:
            scored = analyse(make_context(root), discover().checks).score
        if scored is None:
            self.fail("no score")
        causes = {each.cause: [lost.check for lost in each.slots] for each in scored.losses()}
        self.assertIn("tests-run", causes.get("labelled-pr", []))
        self.assertNotIn("tests-run", causes.get("core-only", []))

    def test_a_label_every_pull_request_gets_gates(self) -> None:
        labeler = {".github/labeler.yml": "gpu:\n  - changed-files:\n      - any-glob-to-any-file: '**'\n"}
        with temp_project({**_PROJECT, **_labelled(), **labeler}) as root:
            self.assertEqual(run_check(tests_run, make_context(root)).status, Status.PASS)

    def test_a_workflow_labelling_its_own_pull_requests_is_named(self) -> None:
        files = {**_PROJECT, **_labelled(), **_labeller("gpu", ".github/workflows/bump.yml")}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("by .github/workflows/bump.yml on its own pull requests", " ".join(map(str, result.details)))

    def test_a_workflow_removing_the_label_does_not_add_it(self) -> None:
        remover = {"uses": "actions-ecosystem/action-remove-labels@v1", "with": {"labels": "gpu"}}
        workflow = {"on": "pull_request", "jobs": {"r": {"runs-on": "ubuntu-latest", "steps": [remover]}}}
        files = {**_PROJECT, **_labelled(), ".github/workflows/remove.yml": json.dumps(workflow)}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertNotIn("remove.yml", " ".join(map(str, result.details)))


if __name__ == "__main__":
    unittest.main()
