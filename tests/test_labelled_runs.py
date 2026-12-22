"""Runs only when a pull request is labelled: before merge, but only where someone labels, so they warn, and the
ledger says so. A label every pull request gets automatically gates."""

from __future__ import annotations

import json
import unittest

from project_validator.analysis import analyse
from project_validator.checks.tests_run import tests_run
from project_validator.core import Status
from project_validator.facts import Command, PartlyRead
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

    def test_a_labeler_that_does_not_parse_adds_no_label_and_is_noted(self) -> None:
        """No crash (#834): the run still warns, and the labeler is noted as read in part."""
        files = {**_PROJECT, **_labelled(), ".github/labeler.yml": "gpu: [\n"}
        with temp_project(files) as root:
            context = make_context(root)
            self.assertEqual(run_check(tests_run, context).status, Status.WARN)
            notes = [(fact.origin.path, fact.subject, fact.reason[:16]) for fact in context.facts.of(PartlyRead)]
        self.assertEqual(notes, [(".github/labeler.yml", "the labels .github/labeler.yml adds", "while parsing a ")])
        # With no run on a label, the labeler is not looked in.
        with temp_project({**_PROJECT, ".github/labeler.yml": "gpu: [\n"}) as root:
            self.assertEqual(make_context(root).facts.of(PartlyRead), ())

    def test_a_label_every_pull_request_gets_gates(self) -> None:
        for glob in ("'**'", "'**/*'", "' * '"):
            with self.subTest(glob=glob):
                labeler = {".github/labeler.yml": f"gpu:\n  - changed-files:\n      - any-glob-to-any-file: {glob}\n"}
                with temp_project({**_PROJECT, **_labelled(), **labeler}) as root:
                    context = make_context(root)
                    self.assertEqual(run_check(tests_run, context).status, Status.PASS)
                    self.assertEqual([command.advisory for command in context.facts.of(Command)], [""])

    def test_each_label_is_looked_up_by_its_own_name(self) -> None:
        """A run on 'cpu' or 'ci (gpu)': the labeler adds the second to every pull request, so it gates."""
        job = {
            "if": "contains(github.event.pull_request.labels.*.name, 'cpu')"
            " || contains(github.event.pull_request.labels.*.name, 'ci (gpu)')",
            "runs-on": "ubuntu-latest",
            "steps": [{"run": "pytest"}],
        }
        workflow = {"on": {"pull_request": {"types": ["labeled"]}}, "jobs": {"gpu": job}}
        labeler = {".github/labeler.yml": "'ci (gpu)':\n  - changed-files:\n      - any-glob-to-any-file: '**'\n"}
        with temp_project({**_PROJECT, ".github/workflows/gpu.yml": json.dumps(workflow), **labeler}) as root:
            self.assertEqual(run_check(tests_run, make_context(root)).status, Status.PASS)

    def test_a_workflow_labelling_its_own_pull_requests_is_named(self) -> None:
        bump, sync = _labeller("gpu", ".github/workflows/bump.yml"), _labeller("gpu", ".github/workflows/sync.yaml")
        with temp_project({**_PROJECT, **_labelled(), **bump, **sync}) as root:
            result = run_check(tests_run, make_context(root))
        self.assertEqual(result.status, Status.WARN)
        said = "by .github/workflows/bump.yml and .github/workflows/sync.yaml on its own pull requests"
        self.assertIn(said, " ".join(map(str, result.details)))

    def test_the_workflows_adding_each_label_are_named(self) -> None:
        """A run on 'cpu' or 'gpu', each added by its own workflow: both are named."""
        job = {
            "if": "contains(github.event.pull_request.labels.*.name, 'cpu')"
            " || contains(github.event.pull_request.labels.*.name, 'gpu')",
            "runs-on": "ubuntu-latest",
            "steps": [{"run": "pytest"}],
        }
        workflow = {"on": {"pull_request": {"types": ["labeled"]}}, "jobs": {"gpu": job}}
        files = {
            **_PROJECT,
            ".github/workflows/gpu.yml": json.dumps(workflow),
            **_labeller("cpu", ".github/workflows/bump.yml"),
            **_labeller("gpu", ".github/workflows/sync.yaml"),
        }
        with temp_project(files) as root:
            [advisory] = [command.advisory for command in make_context(root).facts.of(Command) if command.advisory]
        said = "(by hand, or by .github/workflows/bump.yml and .github/workflows/sync.yaml on its own pull requests)"
        self.assertTrue(advisory.endswith(said), advisory)

    def test_a_workflow_removing_the_label_does_not_add_it(self) -> None:
        remover = {"uses": "actions-ecosystem/action-remove-labels@v1", "with": {"labels": "gpu"}}
        workflow = {"on": "pull_request", "jobs": {"r": {"runs-on": "ubuntu-latest", "steps": [remover]}}}
        files = {**_PROJECT, **_labelled(), ".github/workflows/remove.yml": json.dumps(workflow)}
        with temp_project(files) as root:
            result = run_check(tests_run, make_context(root))
        self.assertNotIn("remove.yml", " ".join(map(str, result.details)))


if __name__ == "__main__":
    unittest.main()
