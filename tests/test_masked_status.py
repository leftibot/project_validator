"""Masked exit statuses (upstream #334): a command whose status is discarded (`|| true`, …) is advisory."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.code_formatting import code_formatting
from project_validator.core import Status
from project_validator.facts import Command
from project_validator.facts.exit_status import Shell, masked, shell_of
from project_validator.facts.shell import CMD, ShellCommand, split_script
from project_validator.facts.tools import ToolRun
from tests.support import GITHUB_WORKFLOW, make_context, temp_project

POSIX = Shell()
ERREXIT = Shell(errexit=True)
STRICT = Shell(errexit=True, pipefail=True)
PYTHON = {"pyproject.toml": "[project]\nname = 'app'\n\n[tool.ruff]\nline-length = 100\n", "src/app.py": ""}


def _reasons(script: str, shell: Shell) -> list[tuple[str, str]]:
    commands = [found for found in split_script(script) if isinstance(found, ShellCommand)]
    return [(command.argv[0], reason) for command, reason in zip(commands, masked(commands, shell), strict=True)]


def _reason(script: str, shell: Shell, program: str = "pytest") -> str:
    return dict(_reasons(script, shell))[program]


class FallbackTests(unittest.TestCase):
    def test_a_fallback_that_succeeds_masks_the_failure(self) -> None:
        self.assertEqual(_reason("pytest || true", STRICT), "|| true")
        self.assertEqual(_reason("pytest || :", STRICT), "|| :")
        self.assertEqual(_reason("pytest || exit 0", STRICT), "|| exit 0")
        self.assertEqual(_reason('pytest || echo "tests failed"', STRICT), "|| echo tests failed")
        # What runs after `&&` runs only when it passes: no fallback.
        self.assertEqual(_reason("pytest && echo ok", STRICT), "")

    def test_a_substitution_s_command_shares_the_reason_of_the_command_it_is_part_of(self) -> None:
        """`test -z "$(gofmt -l .)" || true`: the `|| true` masks `test`, so gofmt cannot fail the step (#479)."""
        self.assertEqual(_reason('test -z "$(gofmt -l .)" || true', STRICT, "gofmt"), "|| true")
        self.assertEqual(_reason('test -z "$(gofmt -l .)"', STRICT, "gofmt"), "")

    def test_a_long_fallback_is_named_by_its_program(self) -> None:
        shown = "echo " + "x" * 19  # the longest shown whole
        self.assertEqual(_reason(f"pytest || {shown}", STRICT), f"|| {shown}")
        self.assertEqual(_reason('pytest || echo "::warning::the tests failed, see the report"', STRICT), "|| echo …")

    def test_a_fallback_is_read_in_the_script_s_own_dialect(self) -> None:
        """cmd's `@` only hides the command's echo: `@exit 1` still fails."""
        for fallback, reason in (("@exit 1", ""), ("@echo failed", "|| echo failed")):
            with self.subTest(fallback=fallback):
                script = split_script(f"pytest || {fallback}", dialect=CMD)
                commands = [found for found in script if isinstance(found, ShellCommand)]
                self.assertEqual(masked(commands, POSIX)[0], reason)

    def test_a_fallback_that_fails_again_keeps_the_failure(self) -> None:
        for script in (
            "pytest || exit 1",
            "pytest || exit",
            "pytest || exit $?",
            "pytest || false",
            "pytest || return 1",
            'pytest || { echo "tests failed"; exit 1; }',
            "pytest || (echo failed && false)",
        ):
            with self.subTest(script=script):
                self.assertEqual(_reason(script, STRICT), "")
        # Without set -e too, before more commands.
        self.assertEqual(_reason("pytest || exit 1\necho done", POSIX), "")

    def test_a_fallback_that_tests_the_status_lets_only_what_it_accepts_through(self) -> None:
        """`|| [ $? -eq 124 ]` accepts only a timeout; any other failure still fails."""
        for script in ("timeout 60 zig build fuzz || [ $? -eq 124 ]", "timeout 60 pytest || [[ $? == 124 ]]"):
            with self.subTest(script=script):
                self.assertEqual(_reasons(script, STRICT)[0][1], "")

    def test_a_fallback_group_that_goes_on_to_the_next_line_is_not_judged(self) -> None:
        self.assertEqual(_reason("pytest || {\n  echo failed\n  exit 1\n}", STRICT), "")

    def test_a_fallback_ends_where_its_line_does(self) -> None:
        self.assertEqual(_reason("pytest || echo hi\necho next", STRICT), "|| echo hi")
        self.assertEqual(_reason("pytest ||\n:", STRICT), "")

    def test_a_retry_masks_the_first_run_only(self) -> None:
        self.assertEqual(_reasons("pytest || pytest --lf", STRICT), [("pytest", "|| pytest --lf"), ("pytest", "")])


class PipeTests(unittest.TestCase):
    def test_without_pipefail_only_the_last_command_of_a_pipe_counts(self) -> None:
        self.assertEqual(
            _reasons("pytest | tee log", ERREXIT), [("pytest", "piped into tee without pipefail"), ("tee", "")]
        )
        self.assertEqual(_reason("pytest |& tee log", ERREXIT), "piped into tee without pipefail")

    def test_with_pipefail_every_command_of_a_pipe_counts(self) -> None:
        self.assertEqual(_reasons("pytest | tee log", STRICT), [("pytest", ""), ("tee", "")])

    def test_set_turns_pipefail_on_and_off(self) -> None:
        for script in ("set -o pipefail", "set -euo pipefail", "set -eo pipefail", "set -o errexit -o pipefail"):
            with self.subTest(script=script):
                self.assertEqual(_reason(f"{script}\npytest | tee log", ERREXIT), "")
        self.assertEqual(_reason("set +o pipefail\npytest | tee log", STRICT), "piped into tee without pipefail")

    def test_a_status_read_after_the_pipe_keeps_the_failure(self) -> None:
        self.assertEqual(_reason('pytest | tee log\nexit "${PIPESTATUS[0]}"', ERREXIT), "")


class SequenceTests(unittest.TestCase):
    def test_without_errexit_a_later_command_s_status_replaces_it(self) -> None:
        self.assertEqual(_reason("pytest; echo done", POSIX), "followed by other commands without set -e")
        self.assertEqual(_reason("pytest\necho done", POSIX), "followed by other commands without set -e")

    def test_without_errexit_the_last_command_and_its_list_count(self) -> None:
        self.assertEqual(_reasons("cd tests && pytest", POSIX), [("cd", ""), ("pytest", "")])
        self.assertEqual(_reason("echo start; pytest", POSIX), "")

    def test_with_errexit_every_command_counts(self) -> None:
        self.assertEqual(_reasons("pytest\necho done", ERREXIT), [("pytest", ""), ("echo", "")])

    def test_set_turns_errexit_on_and_off(self) -> None:
        self.assertEqual(
            _reason("set +e\npytest\nset -e\necho done", ERREXIT), "followed by other commands without set -e"
        )
        self.assertEqual(_reason("set -e\npytest\necho done", POSIX), "")
        self.assertEqual(_reason("set -o errexit\npytest\necho done", POSIX), "")

    def test_a_set_command_is_never_reported(self) -> None:
        """`set -eux -o pipefail` runs before errexit is on, but it only sets options: no failure to mask."""
        self.assertEqual(_reason("set -eux -o pipefail\npytest", POSIX, "set"), "")
        self.assertEqual(_reason("set +e\nset -e\npytest", ERREXIT, "set"), "")

    def test_with_errexit_a_command_before_and_in_the_middle_of_a_script_is_ignored(self) -> None:
        self.assertEqual(_reason("pytest && echo ok\necho next", ERREXIT), "before && in the middle of the script")
        self.assertEqual(_reason("echo first\npytest && echo ok", ERREXIT), "")

    def test_a_status_read_after_the_command_keeps_the_failure(self) -> None:
        self.assertEqual(_reason("pytest\nstatus=$?\necho done\nexit $status", POSIX), "")
        self.assertEqual(_reason("pytest; rc=$?; echo done; exit $rc", POSIX), "")
        self.assertEqual(_reason("pytest\nif [ $? -ne 0 ]; then exit 1; fi", POSIX), "")

    def test_a_command_in_the_background_is_no_gate(self) -> None:
        self.assertEqual(_reason("pytest &\nsleep 5", STRICT), "run in the background")
        self.assertEqual(_reason("pytest &\nwait", STRICT), "run in the background")  # a bare wait returns 0
        self.assertEqual(_reason("pytest &\npid=$!\nwait $other || exit 1", STRICT), "run in the background")
        self.assertEqual(_reason("pytest &\npid=$!\nwait $pid\necho done", POSIX), "run in the background")
        # A fallback that hides the wait's status reads it no more than none (#822).
        for hidden in ("wait $pid || true", 'wait "$pid" || echo failed', "wait $pid || :"):
            with self.subTest(wait=hidden):
                self.assertEqual(_reason(f"pytest &\npid=$!\n{hidden}\necho done", ERREXIT), "run in the background")

    def test_a_background_command_a_checked_wait_names_can_fail(self) -> None:
        """go-github: each module's tests run in the background, and each process id's `wait` fails the script."""
        self.assertEqual(_reason("pytest &\npid=$!\nwait $pid\necho done", ERREXIT), "")
        self.assertEqual(_reason("pytest &\npid=$!\nwait $pid || exit 1\necho done", POSIX), "")
        self.assertEqual(_reason('pytest &\npid=$!\nif ! wait "$pid"; then exit 1; fi', POSIX), "")
        self.assertEqual(_reason("pytest &\npid=$!\nwait $pid\nstatus=$?\nexit $status", POSIX), "")
        loop = (
            'for dir in a b; do\n  (cd "$dir" && pytest) &\n  PIDS="$PIDS $!"\ndone\n'
            'for pid in $PIDS; do\n  if wait "$pid"; then echo ok; else EXIT_CODE=1; fi\ndone\nexit "$EXIT_CODE"'
        )
        self.assertEqual(_reason(loop, POSIX), "")
        self.assertEqual(
            _reason('pytest &\npids+=($!)\nfor p in "${pids[@]}"; do wait "$p" || exit 1; done', POSIX), ""
        )


class ConditionTests(unittest.TestCase):
    def test_a_condition_selects_a_branch_and_is_no_gate(self) -> None:
        self.assertEqual(
            _reasons("if ruff check .; then echo ok; fi", STRICT), [("ruff", "an if condition"), ("echo", "")]
        )
        self.assertEqual(_reason("while pytest; do :; done", STRICT), "a while condition")
        self.assertEqual(_reason("until pytest; do :; done", STRICT), "an until condition")
        self.assertEqual(_reason("! pytest", STRICT), "negated by !")
        self.assertEqual(_reason("if [ -f x ]; then echo; elif pytest; then :; fi", STRICT), "an elif condition")

    def test_a_condition_whose_failure_takes_a_branch_that_only_fails_can_fail_the_script(self) -> None:
        """`if ! git diff --exit-code; then echo …; exit 1; fi` (#808)."""
        for script, expected in (
            ("if ! pytest; then echo failed; exit 1; fi\necho done", ""),
            ("if pytest; then :; else echo failed >&2; false; fi\necho done", ""),
            ("if [ -n x ]; then :; elif ! pytest; then exit 2; fi\necho done", ""),
            # Its failure takes no branch, a branch that goes on, or its success fails.
            ("if ! pytest; then echo failed; fi\necho done", "an if condition"),
            ("if ! pytest; then exit 1; make; fi\necho done", "an if condition"),
            ("if pytest; then exit 1; fi\necho done", "an if condition"),
            ("if pytest; then :; elif true; then :; else exit 1; fi\necho done", "an if condition"),
            ("if ! pytest | tee log; then exit 1; fi\necho done", "an if condition"),
            ("if ! pytest && mypy; then exit 1; fi\necho done", "an if condition"),
        ):
            with self.subTest(script=script):
                self.assertEqual(_reason(script, POSIX), expected)
        # Piped or compound, the condition is no lone command: none in it is marked.
        for script, program in (
            ("if ! pytest | tee log; then exit 1; fi", "tee"),
            ("if { pytest; }; then :; else exit 1; fi", "pytest"),
        ):
            with self.subTest(script=script):
                self.assertEqual(_reason(script + "\necho done", POSIX, program), "an if condition")

    def test_every_command_of_a_condition_list_is_a_condition(self) -> None:
        self.assertEqual(
            _reasons("if mypy . && pytest; then :; fi", STRICT),
            [("mypy", "an if condition"), ("pytest", "an if condition"), (":", "")],
        )


class BranchEndTests(unittest.TestCase):
    """Upstream #775: the last command of a branch ends the script when its `if` or `case` does."""

    GOES_ON = "followed by other commands without set -e"

    def test_each_branch_s_last_command_ends_a_script_its_if_ends(self) -> None:
        script = "if [ -f go.sum ]; then\n  go vet ./...\n  go test -race ./...\n"
        script += "elif [ -f x ]; then\n  go test -short ./...\nelse\n  go test ./...\nfi\n"
        reasons = [reason for _program, reason in _reasons(script, POSIX)]
        self.assertEqual(reasons, ["an if condition", self.GOES_ON, "", "an elif condition", "", ""])

    def test_each_case_branch_s_last_command_ends_a_script_its_case_ends(self) -> None:
        script = 'case "$OS" in\n  linux) make lint; pytest ;;\n  *) pytest -x ;;\nesac\n'
        self.assertEqual([reason for _program, reason in _reasons(script, POSIX)], [self.GOES_ON, "", ""])

    def test_a_branch_ends_the_script_only_through_every_compound_around_it(self) -> None:
        nested = 'if [ -n "$CI" ]; then\n  { make; pytest; }\nfi\n'
        self.assertEqual(_reasons(nested, POSIX)[-1], ("pytest", ""))
        self.assertEqual(_reasons(f"{nested}echo done", POSIX)[-2], ("pytest", self.GOES_ON))
        # More script after the step's own (a GitLab job's next line): nothing ends it.
        commands = [found for found in split_script("if true; then pytest; fi") if isinstance(found, ShellCommand)]
        self.assertEqual(masked(commands, POSIX, followed=True)[-1], self.GOES_ON)

    def test_a_group_or_subshell_in_a_branch_ends_the_script_with_it(self) -> None:
        for script in (
            "if [ -n x ]; then { make; pytest; }; else make; fi\n",
            "if [ -n x ]; then ( make; pytest ); else make; fi\n",
        ):
            with self.subTest(script=script):
                self.assertEqual(_reasons(script, POSIX)[2], ("pytest", ""))

    def test_a_loop_s_body_never_ends_the_script(self) -> None:
        """Only the last pass's status is the loop's: a failure in an earlier one is lost."""
        script = "for f in a b; do\n  if c; then pytest; else make; fi\ndone\n"
        self.assertEqual(_reasons(script, POSIX)[1], ("pytest", self.GOES_ON))

    def test_an_inner_else_branch_ends_the_script_its_outer_branch_ends(self) -> None:
        script = "if a; then\n  if b; then x; else pytest; fi\nelse\n  make\nfi\n"
        self.assertEqual(_reasons(script, POSIX)[3], ("pytest", ""))

    def test_a_function_s_body_is_read_whether_compound_or_simple(self) -> None:
        for script in ("f() pytest\nf\n", "f() { pytest; }\nf\n"):
            with self.subTest(script=script):
                self.assertEqual(_reasons(script, POSIX), [("pytest", self.GOES_ON), ("f", "")])

    def test_a_function_s_body_gives_its_last_command_no_operator(self) -> None:
        """A definition is followed by nothing: what runs after the body is the caller's."""
        [found] = [one for one in split_script("f() ( pytest )\nf\n") if isinstance(one, ShellCommand)][:1]
        self.assertEqual((found.argv, found.operator), (("pytest",), ""))

    def test_a_subshell_s_last_command_takes_the_fallback_after_it(self) -> None:
        self.assertEqual(_reasons("( make ) || true\n", POSIX)[0], ("make", "|| true"))

    def test_the_commands_of_a_compound_command_s_redirection_are_read(self) -> None:
        script = 'while read f; do clang-format "$f"; done < <(git ls-files)\n'
        self.assertIn("git", [found for found, _reason in _reasons(script, POSIX)])


class NestedTests(unittest.TestCase):
    def test_a_command_substitution_s_commands_are_not_judged(self) -> None:
        self.assertEqual(_reasons("echo $(pytest)", STRICT), [("pytest", ""), ("echo", "")])

    def test_an_assignment_s_substitution_has_the_assignment_s_status(self) -> None:
        """`X=$(tool …)` then `if [ -n "$X" ]`: errexit fails on the assignment, outside the `if` (upstream #471)."""
        script = 'DETEKT_ISSUES=$(detekt-cli --input "$FILES")\nif [ -n "$DETEKT_ISSUES" ]; then\n  exit 1\nfi\n'
        self.assertEqual(_reasons(script, ERREXIT), [("detekt-cli", ""), ("[", "an if condition"), ("exit", "")])
        self.assertEqual(
            _reason(f"{script}echo done", POSIX, "detekt-cli"), "followed by other commands without set -e"
        )
        self.assertEqual(_reason("X=$(pytest) || true", STRICT), "|| true")
        self.assertEqual(_reason("if X=$(pytest); then :; fi", STRICT), "an if condition")
        # So has a command of only a redirection (POSIX: the status of its last substitution).
        self.assertEqual(_reason('>"$(pytest)" || true', STRICT), "|| true")

    def test_a_fallback_inside_a_substitution_masks_its_pipeline(self) -> None:
        """`checked=$(mutmut results | grep -vc x || true)`: the inner `|| true` masks both commands (#556)."""
        script = "checked=$(mutmut results | grep -vc x || true)\necho done"
        self.assertEqual(_reasons(script, STRICT)[:2], [("mutmut", "|| true"), ("grep", "|| true")])
        self.assertEqual(_reason("X=$(pytest | tee log)", STRICT), "")


class ShellOfTests(unittest.TestCase):
    def test_a_shell_command_line_s_options(self) -> None:
        self.assertEqual(shell_of("bash --noprofile --norc -eo pipefail {0}"), STRICT)
        self.assertEqual(shell_of("bash -e {0}"), ERREXIT)
        self.assertEqual(shell_of("bash -l {0}"), POSIX)
        self.assertEqual(shell_of("bash -el {0}"), ERREXIT)
        self.assertEqual(shell_of("sh -c"), POSIX)

    def test_a_program_that_is_not_a_shell_has_no_options_to_read(self) -> None:
        self.assertIsNone(shell_of("msys2 {0}"))
        self.assertIsNone(shell_of("pwsh -command . '{0}'"))


def _workflow(*steps: Mapping[str, object], **job: object) -> dict[str, str]:
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"check": {"runs-on": "ubuntu-latest", "steps": steps, **job}}})}


def _advisory(files: dict[str, str]) -> dict[str, str]:
    with temp_project(files) as root:
        return {run.tool: run.advisory for run in make_context(root).facts.of(ToolRun)}


class GitHubTests(unittest.TestCase):
    def test_the_default_shell_has_errexit_but_no_pipefail(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check . | tee lint.log\nruff format --check .\necho done"})}
        self.assertEqual(_advisory(files), {"ruff check": "piped into tee without pipefail", "ruff format": ""})

    def test_an_explicit_bash_shell_has_pipefail(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check . | tee lint.log", "shell": "bash"})}
        self.assertEqual(_advisory(files), {"ruff check": ""})
        defaults = _workflow({"run": "ruff check . | tee lint.log"}, defaults={"run": {"shell": "bash"}})
        self.assertEqual(_advisory({**PYTHON, **defaults}), {"ruff check": ""})

    def test_a_shell_without_errexit_masks_all_but_the_last_command(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check .\necho done", "shell": "bash -l {0}"})}
        self.assertEqual(_advisory(files), {"ruff check": "followed by other commands without set -e"})

    def test_powershell_is_not_judged(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check . | Out-File lint.log", "shell": "pwsh"})}
        self.assertEqual(_advisory(files), {"ruff check": ""})

    def test_a_shell_an_expression_names_is_not_judged(self) -> None:
        step = {"run": "ruff check .\necho done", "shell": "bash ${{ vars.BASH_FLAGS }} {0}"}
        self.assertEqual(_advisory({**PYTHON, **_workflow(step)}), {"ruff check": ""})

    def test_a_masked_command_in_a_scheduled_workflow_stays_masked(self) -> None:
        """Running only after merge leaves a run a weaker gate; `|| true` leaves it none (#556), and says when it runs
        (#917)."""
        scheduled = {"on": {"schedule": [{"cron": "0 3 * * 6"}]}}
        steps = [{"run": "ruff check . || true"}, {"run": "ruff format --check ."}]
        workflow = {"jobs": {"check": {"runs-on": "ubuntu-latest", "steps": steps}}}
        advisory = _advisory({**PYTHON, GITHUB_WORKFLOW: json.dumps({**scheduled, **workflow})})
        self.assertEqual(advisory["ruff check"], "|| true; it runs only after merge (on: schedule)")
        self.assertTrue(advisory["ruff format"].startswith("it runs only after merge"), advisory)

    def test_continue_on_error_still_wins(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff check . || true", "continue-on-error": True})}
        self.assertEqual(_advisory(files), {"ruff check": "continue-on-error"})

    def test_the_finding_says_why_the_run_cannot_fail(self) -> None:
        files = {**PYTHON, **_workflow({"run": "ruff format --check . || true"})}
        with temp_project(files) as root:
            result = code_formatting.run(make_context(root))
        self.assertNotEqual(result.status, Status.PASS, result)
        self.assertIn("ruff format runs in CI but cannot fail it (|| true)", result.details, result)


class GitLabTests(unittest.TestCase):
    def _advisory(self, script: list[str], **job: object) -> list[str]:
        with temp_project({".gitlab-ci.yml": json.dumps({"check": {"script": script, **job}})}) as root:
            return [command.advisory for command in make_context(root).facts.of(Command) if not command.via]

    def test_gitlab_s_bash_has_errexit_and_pipefail(self) -> None:
        self.assertEqual(self._advisory(["ruff check . | tee lint.log"]), ["", ""])
        self.assertEqual(self._advisory(["ruff check . || true"]), ["|| true", ""])

    def test_the_lines_of_before_script_and_script_are_one_script(self) -> None:
        """GitLab runs before_script and script as one script: errexit skips `&&` failures except on the last line."""
        middle = "before && in the middle of the script"
        self.assertEqual(self._advisory(["ruff check . && echo ok", "pytest"]), [middle, "", ""])
        self.assertEqual(self._advisory(["pytest", "ruff check . && echo ok"]), ["", "", ""])
        self.assertEqual(self._advisory(["pytest"], before_script=["ruff check . && echo ok"]), [middle, "", ""])

    def test_a_set_on_one_line_holds_for_the_lines_after_it(self) -> None:
        masked = "followed by other commands without set -e"
        self.assertEqual(self._advisory(["set +e", "ruff check .", "echo done"]), ["", masked, ""])
        self.assertEqual(self._advisory(["set +e", "set -e", "ruff check .", "echo done"])[2], "")

    def test_after_script_cannot_fail_the_job(self) -> None:
        """GitLab ignores after_script's exit status."""
        after = "in after_script, whose failure GitLab ignores"
        self.assertEqual(self._advisory(["pytest"], after_script=["ruff check .", "echo done"]), ["", after, after])


class ExpandedTests(unittest.TestCase):
    def test_a_make_recipe_line_is_a_shell_without_errexit(self) -> None:
        for recipe, reason in (
            ("ruff check .; echo done", "followed by other commands without set -e"),
            ("ruff check . && echo done", ""),
            ("-ruff check .", "make ignores its failure (-)"),
        ):
            with self.subTest(recipe=recipe):
                files = {**PYTHON, "Makefile": f"lint:\n\t{recipe}\n", **_workflow({"run": "make lint"})}
                self.assertEqual(_advisory(files)["ruff check"], reason)

    def test_a_just_recipe_line_after_a_dash_is_ignored(self) -> None:
        files = {**PYTHON, "justfile": "lint:\n    -ruff check .\n", **_workflow({"run": "just lint"})}
        self.assertEqual(_advisory(files)["ruff check"], "just ignores its failure (-)")

    def test_a_package_script_is_a_shell_without_errexit(self) -> None:
        package = {"name": "app", "scripts": {"lint": "eslint . || true"}, "devDependencies": {"eslint": "9"}}
        files = {"package.json": json.dumps(package), "index.js": "", **_workflow({"run": "npm run lint"})}
        self.assertEqual(_advisory(files)["eslint"], "|| true")

    def test_a_shell_script_file_s_options_come_from_the_shell_that_runs_it(self) -> None:
        masking = "followed by other commands without set -e"
        for script, run, reason in (
            ("#!/bin/bash\nruff check .\necho done\n", "./ci/lint.sh", masking),
            ("#!/bin/bash -e\nruff check .\necho done\n", "./ci/lint.sh", ""),
            ("#!/usr/bin/env -S bash -e\nruff check .\necho done\n", "./ci/lint.sh", ""),
            ("#!/bin/bash -e\nruff check .\necho done\n", "bash ci/lint.sh", masking),
            ("ruff check .\necho done\n", "bash -e ci/lint.sh", ""),
            ("#!/usr/bin/env bash\nset -euo pipefail\nruff check . | tee log\n", "bash ci/lint.sh", ""),
            ("ruff check .\necho done\n", ". ci/lint.sh", ""),
        ):
            with self.subTest(script=script, run=run):
                files = {**PYTHON, "ci/lint.sh": script, **_workflow({"run": run})}
                self.assertEqual(_advisory(files)["ruff check"], reason)


if __name__ == "__main__":
    unittest.main()
