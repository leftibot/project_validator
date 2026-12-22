"""Advisory runs: a tool in a step or job that cannot fail the pipeline (`continue-on-error`) satisfies no check.

The finding says it runs, and why it cannot fail."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Status
from project_validator.facts.exit_status import only_fails
from project_validator.facts.tools import ToolRun
from tests.support import GITHUB_WORKFLOW, make_context, run_check, temp_project

PYTHON = {
    "pyproject.toml": "[project]\nname = 'app'\n\n[tool.ruff]\nline-length = 100\n",
    "src/app.py": "",
}


def _workflow(*steps: object, **job: object) -> dict[str, str]:
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"check": {"runs-on": "ubuntu-latest", "steps": steps, **job}}})}


class OnlyFailsTests(unittest.TestCase):
    """A script that can only end in failure: what it prints, then `exit 1` or `false` (upstream #783)."""

    def test_printing_then_failing_only_fails(self) -> None:
        for script in (
            "exit 1",
            " false ",
            "exit 23",
            'echo "a; b"\nexit 1',
            "printf 'x\\n' && exit 2",
            "echo x; false",
            ": note\ntrue\nexit 1",
            "echo x >> $GITHUB_STEP_SUMMARY\nexit 1",
            "echo $(./report.sh)\nexit 1",  # whatever the substitution does, the script goes on
            "echo x || true\nexit 1",
            "# why\nexit 1",
        ):
            with self.subTest(script=script):
                self.assertIs(only_fails(script), True)

    def test_a_script_that_may_end_otherwise_does_not(self) -> None:
        for script in (
            "",
            "echo lint failed",
            "echo 1",
            "echo a\necho b",
            "exit 0",
            "exit",  # the status of the command before it
            "exit 1 2",  # too many arguments: the shell does not exit
            "exit one",
            "echo x || exit 1",  # the print succeeds: `exit` never runs
            "echo x || false",
            "false\n(",  # what does not parse may end otherwise
            "exit 1\necho after",
            "! false",
            "exit 1 | cat",  # the pipeline's status is `cat`'s
            "if [ -f report.txt ]; then exit 0; fi\nexit 1",
            "exit 0\nexit 1",
            "./report.sh\nexit 1",  # only a print is known to go on to the next command
            "echo 'unclosed\nexit 1",
        ):
            with self.subTest(script=script):
                self.assertIs(only_fails(script), False)


class AdvisoryRunTests(unittest.TestCase):
    def test_a_run_in_an_advisory_step_says_why_it_cannot_fail(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check .", "continue-on-error": True}, {"run": "ruff format ."})}
        with temp_project(files) as root:
            runs = make_context(root).facts.of(ToolRun)
        self.assertEqual(
            {(run.tool, run.advisory) for run in runs}, {("ruff check", "continue-on-error"), ("ruff format", "")}
        )

    def test_an_advisory_run_is_no_gate_and_the_finding_says_it_runs(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff format --check .", "continue-on-error": True})}
        result = run_check(code_formatting, files)
        self.assertEqual(result.status, Status.FAIL, result)  # it cannot fail CI
        self.assertIn("ruff format runs in CI but cannot fail it (continue-on-error)", result.details, result)

    def test_a_gating_run_beside_an_advisory_one_passes(self) -> None:
        steps = ({"run": "ruff check .", "continue-on-error": True}, {"run": "ruff check src"})
        result = run_check(static_analysis, {**PYTHON, **_workflow(*steps)})
        self.assertEqual(result.status, Status.PASS, result)
        self.assertFalse([detail for detail in result.details if "cannot fail" in detail], result)

    def test_a_step_whose_failure_a_later_step_fails_the_job_on_is_no_advisory_run(self) -> None:
        """A later step that fails the job on the step's failure makes it gate (#221, fastapi); reporting does not."""
        run = {"id": "lint", "run": "ruff check .", "continue-on-error": True}
        for last, gates in (
            ({"if": "steps.lint.outcome == 'failure'", "run": "exit 1"}, True),
            ({"if": "${{ steps.lint.outcome == 'failure' }}", "run": "false"}, True),
            ({"if": "steps.lint.outcome == 'failure'", "run": "echo lint failed"}, False),
            ({"if": "steps.other.outcome == 'failure'", "run": "exit 1"}, False),
        ):
            with self.subTest(last=last), temp_project({**PYTHON, **_workflow(run, last)}) as root:
                runs = make_context(root).facts.of(ToolRun)
                advisory = {found.advisory for found in runs if found.tool == "ruff check"}
                self.assertEqual(advisory, {""} if gates else {"continue-on-error"})

    FAILED = "steps.lint.outcome == 'failure'"
    LINT: Mapping[str, object] = {"id": "lint", "run": "ruff check .", "continue-on-error": True}
    FORMAT: Mapping[str, object] = {"id": "format", "run": "ruff format --check .", "continue-on-error": True}

    def _advisory(self, *steps: object) -> dict[str, str]:
        """Why each tool's run cannot fail CI ("" when it can)."""
        with temp_project({**PYTHON, **_workflow(*steps)}) as root:
            return {found.tool: found.advisory for found in make_context(root).facts.of(ToolRun)}

    def test_the_step_that_fails_the_job_may_print_first(self) -> None:
        """Upstream #783: EnergyPlus prints a line, then `exit 1`."""
        for script, gates in (
            ('echo "One or more checks reported findings; see the failed steps above."\nexit 1', True),
            ("echo lint failed || exit 1", False),  # the print succeeds: `exit` never runs
        ):
            with self.subTest(script=script):
                advisory = self._advisory(self.LINT, {"if": self.FAILED, "run": script})
                self.assertEqual(advisory["ruff check"], "" if gates else "continue-on-error")

    def test_what_is_no_step_is_passed_over(self) -> None:
        advisory = self._advisory("not a step", self.LINT, {"if": self.FAILED, "run": "exit 1"})
        self.assertEqual(advisory["ruff check"], "")

    def test_a_step_without_a_script_fails_no_job(self) -> None:
        advisory = self._advisory(self.LINT, {"if": self.FAILED, "uses": "actions/github-script@v7"})
        self.assertEqual(advisory["ruff check"], "continue-on-error")

    def test_each_step_the_condition_fails_the_job_on_is_rechecked(self) -> None:
        other = "steps.format.outcome == 'failure'"
        for condition, lint, formatting in (
            (f"{other} || {self.FAILED}", True, True),
            (f"{self.FAILED} ||\n{other}\n", True, True),
            (f"${{{{ always() && ({other} || {self.FAILED}) }}}}", True, True),
            (f"{other} && {self.FAILED}", False, False),  # only when both failed
            (f"always() && {self.FAILED}", True, False),
            (f"failure() && {self.FAILED}", False, False),  # a step that continues on error is no failure
            ("steps.lint.outcome != 'success'", True, False),
            ("steps.lint.outcome == 'success'", False, False),
            (f"{self.FAILED} && github.event_name == 'pull_request'", True, False),  # holds in some runs
        ):
            with self.subTest(condition=condition):
                advisory = self._advisory(self.LINT, self.FORMAT, {"if": condition, "run": "exit 1"})
                expected = {"ruff check": lint, "ruff format": formatting}
                self.assertEqual({tool: why == "" for tool, why in advisory.items()}, expected)

    def test_an_allow_failure_job_runs_its_tools_advisedly(self) -> None:
        pipeline = {"style": {"script": ["ruff format --check ."], "allow_failure": True}}
        result = run_check(code_formatting, {**PYTHON, ".gitlab-ci.yml": json.dumps(pipeline)})
        self.assertNotEqual(result.status, Status.PASS, result)
        self.assertIn("ruff format runs in CI but cannot fail it (allow_failure)", result.details, result)
