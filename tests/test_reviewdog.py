"""The reviewdog actions (upstream #564): each runs one linter (`reviewdog.toml`) and only reports.

`fail_level` (or the older `fail_on_error`) makes it fail."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Status
from project_validator.facts import Command
from project_validator.policy_tables import load
from project_validator.tools.reviewdog import REVIEWDOG_ACTIONS, advisory
from tests.support import GITHUB_WORKFLOW, claimed_by_a_known_tool, make_context, temp_project

GO = {"go.mod": "module example.com/a\n\ngo 1.22\n", "main.go": "package main\n\nfunc main() {}\n"}
SCRIPTS = {"scripts/deploy.sh": "#!/bin/sh\necho deploy\n"}


def _workflow(action: str, **inputs: str) -> dict[str, str]:
    step: dict[str, object] = {"uses": f"reviewdog/action-{action}@v1"}
    if inputs:
        step["with"] = inputs
    job = {"runs-on": "ubuntu-latest", "steps": [{"uses": "actions/checkout@v5"}, step]}
    return {GITHUB_WORKFLOW: json.dumps({"on": "pull_request", "jobs": {"lint": job}})}


def _commands(files: Mapping[str, str]) -> list[Command]:
    with temp_project(files) as root:
        facts = make_context(root).facts
    return [command for command in facts.of(Command) if "reviewdog/action-" in command.line]


class ReviewdogTests(unittest.TestCase):
    def test_each_action_runs_its_linter_with_its_inputs(self) -> None:
        (command,) = _commands(_workflow("golangci-lint", golangci_lint_flags="--timeout 5m"))
        self.assertEqual(command.argv, ("golangci-lint", "run", "--timeout", "5m"))
        (command,) = _commands(_workflow("eslint"))
        self.assertEqual(command.argv, ("eslint", "."))
        (command,) = _commands(_workflow("staticcheck", staticcheck_flags="-checks all"))
        self.assertEqual(command.argv, ("staticcheck", "-checks", "all", "./..."))
        (command,) = _commands(_workflow("black"))
        self.assertEqual(command.argv, ("black", "--diff", "--quiet", "--check", "."))

    def test_a_workdir_is_where_the_linter_runs(self) -> None:
        commands = _commands(_workflow("golangci-lint", workdir="backend"))
        self.assertEqual([command.argv[0] for command in commands], ["cd", "golangci-lint"])
        # An absolute one is outside the checkout; the action runs in no container.
        self.assertEqual(_commands(_workflow("golangci-lint", workdir="/srv/app"))[-1].directory, "/srv/app")

    def test_by_default_it_only_reports(self) -> None:
        self.assertTrue(all(command.advisory for command in _commands(_workflow("shellcheck"))))
        self.assertIn("fail_level is none", advisory({}))

    def test_fail_level_or_fail_on_error_makes_it_a_gate(self) -> None:
        for inputs in ({"fail_level": "error"}, {"fail_level": "any"}, {"fail_on_error": "true"}):
            with self.subTest(inputs=inputs):
                self.assertEqual(advisory(inputs), "")
                self.assertFalse(any(command.advisory for command in _commands(_workflow("shellcheck", **inputs))))

    def test_a_fail_level_above_the_reported_level_fails_on_nothing(self) -> None:
        self.assertEqual(
            advisory({"fail_level": "error", "level": "warning"}),
            "reviewdog reports at level warning, below its fail_level error, so nothing fails",
        )
        self.assertEqual(advisory({"fail_level": "warning", "level": "error"}), "")

    def test_the_lint_counts_only_as_a_gate(self) -> None:
        """reviewdog/action-shellcheck only reports by default (upstream #487)."""
        with temp_project({**SCRIPTS, **_workflow("shellcheck")}) as root:
            advisory_only = static_analysis.run(make_context(root))
        self.assertNotEqual(advisory_only.status, Status.PASS)
        self.assertIn("reviewdog only reports", " ".join(advisory_only.details))
        with temp_project({**SCRIPTS, **_workflow("shellcheck", fail_level="error")}) as root:
            gate = static_analysis.run(make_context(root))
        self.assertEqual((gate.status, gate.message), (Status.PASS, "shellcheck runs"))

    def test_go_static_analysis_through_reviewdog(self) -> None:
        with temp_project({**GO, **_workflow("golangci-lint", fail_level="error")}) as root:
            self.assertEqual(static_analysis.run(make_context(root)).status, Status.PASS)

    def test_the_suggester_makes_a_formatter_s_rewrite_a_check_when_it_can_fail(self) -> None:
        """action-suggester with `fail_level` fails the job when the formatter changed a file; else it only shows."""
        files = {"R/a.R": "f <- function() 1\n", "DESCRIPTION": "Package: a\nVersion: 0.1\n"}
        steps = [{"uses": "actions/checkout@v5"}, {"run": "air format ."}]

        def result(**inputs: str) -> Status:
            suggester: dict[str, object] = {
                "uses": "reviewdog/action-suggester@v1",
                "with": {"tool_name": "air", **inputs},
            }
            job = {"runs-on": "ubuntu-latest", "steps": [*steps, suggester]}
            workflow = {GITHUB_WORKFLOW: json.dumps({"on": "pull_request", "jobs": {"format": job}})}
            with temp_project({**files, **workflow}) as root:
                return code_formatting.run(make_context(root)).status

        self.assertEqual(result(level="error", fail_level="error"), Status.PASS)
        self.assertNotEqual(result(), Status.PASS)

    def test_every_action_is_known_and_its_linter_a_tool_the_validator_knows(self) -> None:
        table = load("reviewdog")["actions"]
        self.assertEqual({action.name for action in REVIEWDOG_ACTIONS}, {f"reviewdog/action-{name}" for name in table})
        for name, entry in table.items():
            if entry.get("shows_changes"):
                continue  # the suggester's `git diff --exit-code` is read by the formatting check, not claimed
            with self.subTest(action=name):
                self.assertTrue(claimed_by_a_known_tool(tuple(entry["command"])), entry["command"])


if __name__ == "__main__":
    unittest.main()
