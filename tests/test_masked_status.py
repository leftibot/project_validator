"""Masked exit statuses (upstream #334): a command whose status is discarded (`|| true`, …) is advisory."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.core import Status
from emptyproof.facts import Command, ShellFunctions, Unknown
from emptyproof.facts.exit_status import Shell, masked, shell_of
from emptyproof.facts.shell import CMD, ShellCommand, split_script
from emptyproof.facts.tools import ToolRun
from emptyproof.limits import SHELL_CALLS
from tests.support import GITHUB_WORKFLOW, make_context, project_facts, temp_project

POSIX = Shell()
ERREXIT = Shell(errexit=True)
STRICT = Shell(errexit=True, pipefail=True)
PYTHON = {"pyproject.toml": "[project]\nname = 'app'\n\n[tool.ruff]\nline-length = 100\n", "src/app.py": ""}


def _reasons(script: str, shell: Shell) -> list[tuple[str, str]]:
    commands = [found for found in split_script(script) if isinstance(found, ShellCommand)]
    return [(command.argv[0], reason) for command, reason in zip(commands, masked(commands, shell), strict=True)]


def _reason(script: str, shell: Shell, program: str = "pytest") -> str:
    return dict(_reasons(script, shell))[program]


class FunctionTests(unittest.TestCase):
    """Upstream #804: a function's commands are judged where it is called."""

    def test_the_body_s_last_command_gives_the_call_its_status(self) -> None:
        self.assertEqual(
            _reasons("check() { make; pytest; }\ncheck\n", POSIX),
            [("make", "followed by other commands without set -e"), ("pytest", "")],
        )

    def test_the_call_s_fallback_masks_the_body(self) -> None:
        self.assertEqual(_reason("check() { make; pytest; }\ncheck || true\n", ERREXIT), "|| true")

    def test_set_e_before_the_call_holds_in_the_body(self) -> None:
        script = "check() { make; pytest; }\nset -e\ncheck\necho done\n"
        self.assertEqual(_reasons(script, POSIX), [("set", ""), ("make", ""), ("pytest", ""), ("echo", "")])

    def test_a_status_read_after_the_call_reads_the_body_s_last_command(self) -> None:
        commands = list(split_script("check() { make; pytest; }\ncheck\nrc=$?\n"))
        self.assertEqual(
            [(found.argv[0], found.checked) for found in commands if isinstance(found, ShellCommand)],
            [("make", False), ("pytest", True)],
        )
        same_line = [
            found for found in split_script("check() { pytest; }\ncheck; rc=$?\n") if isinstance(found, ShellCommand)
        ]
        self.assertEqual([(found.argv[0], found.checked) for found in same_line], [("pytest", True)])

    def test_a_call_as_a_condition_makes_the_body_s_commands_conditions(self) -> None:
        self.assertEqual(_reason("check() { pytest; }\nif check; then echo ok; fi\n", ERREXIT), "an if condition")
        self.assertEqual(_reason("check() pytest\nwhile check; do :; done\n", ERREXIT), "a while condition")

    def test_a_call_that_runs_nothing_gives_no_command_its_status(self) -> None:
        reasons = _reasons("check() { x=1; }\nmake\ncheck || true\n", POSIX)
        self.assertEqual(reasons, [("make", "followed by other commands without set -e"), ("true", "")])

    def test_a_body_s_commands_run_where_the_outermost_call_is(self) -> None:
        """Nested calls, and a substitution in the body, are listed at the call, after what runs before it."""
        nested = "outer() {\n  inner\n}\ninner() { pytest; }\nmake\nouter\n"
        substituted = 'check() {\n  echo "$(pytest)"\n}\nmake\ncheck\n'
        for script, expected in ((nested, ["make", "pytest"]), (substituted, ["make", "pytest", "echo"])):
            with self.subTest(script=script):
                self.assertEqual([program for program, _ in _reasons(script, POSIX)], expected)


class NeighbourTests(unittest.TestCase):
    """What a command's neighbours tell about its status."""

    def test_a_status_read_later_on_the_line_is_the_last_command_s(self) -> None:
        commands = [found for found in split_script("make; pytest; rc=$?\n") if isinstance(found, ShellCommand)]
        self.assertEqual([(found.argv[0], found.checked) for found in commands], [("make", False), ("pytest", True)])

    def test_a_background_command_keeps_its_status_from_the_compound_s_fallback(self) -> None:
        self.assertEqual(_reasons("( make & ) || true\n", ERREXIT)[0], ("make", "run in the background"))

    def test_each_assignment_gives_its_status_to_its_own_substitution(self) -> None:
        commands = [found for found in split_script("x=$(make); y=$(pytest)\n") if isinstance(found, ShellCommand)]
        self.assertEqual([(found.argv, found.operator) for found in commands], [(("make",), ";"), (("pytest",), "")])

    def test_an_assignment_whose_substitution_does_not_parse_has_no_command(self) -> None:
        self.assertEqual([type(found).__name__ for found in split_script("x=$(if)\n")], ["Unsplittable"])
        # The next line's `$?` is no command's on that line: there is none.
        kinds = [type(found).__name__ for found in split_script("x=$(if)\necho $?\n")]
        self.assertEqual(kinds, ["Unsplittable", "ShellCommand"])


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

    def test_a_background_command_records_what_follows_it_up_to_the_next_one(self) -> None:
        """`pid=$!` after the second names the second alone: the first and the third are waited for by nothing."""
        self.assertEqual(
            _reasons("a &\nb &\npid=$!\nc &\nwait $pid\n", STRICT),
            [("a", "run in the background"), ("b", ""), ("c", "run in the background"), ("wait", "")],
        )
        self.assertEqual(
            _reasons("a &\nb &\npid=$!\nwait $pid\n", STRICT), [("a", "run in the background"), ("b", ""), ("wait", "")]
        )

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
        """Its body runs at the call, which ends the script (#804)."""
        for script in ("f() pytest\nf\n", "f() { pytest; }\nf\n"):
            with self.subTest(script=script):
                self.assertEqual(_reasons(script, POSIX), [("pytest", "")])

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


_LIB = {"ci/lib.sh": "lint() {\n  ruff check .\n  ruff format --check .\n}\n"}


class SourcedFunctionTests(unittest.TestCase):
    """Upstream #804: a sourced script's functions run where its caller calls them."""

    def test_a_sourced_function_runs_at_the_call(self) -> None:
        files = {**PYTHON, **_LIB, **_workflow({"run": "source ci/lib.sh\nlint"})}
        self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""})

    def test_the_call_s_fallback_masks_a_sourced_function(self) -> None:
        files = {**PYTHON, **_LIB, **_workflow({"run": "source ci/lib.sh\nlint || true"})}
        self.assertEqual(_advisory(files), {"ruff check": "|| true", "ruff format": "|| true"})

    def test_a_script_sourced_with_a_dot_shares_its_functions(self) -> None:
        files = {**PYTHON, **_LIB, **_workflow({"run": ". ci/lib.sh\nlint"})}
        self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""})

    def test_a_sourced_function_never_called_runs_nothing(self) -> None:
        self.assertEqual(_advisory({**PYTHON, **_LIB, **_workflow({"run": ". ci/lib.sh\necho done"})}), {})
        self.assertEqual(_advisory({**PYTHON, **_LIB, **_workflow({"run": '. ci/lib.sh\necho "$X"'})}), {})

    def test_a_sourced_function_a_command_names_counts_as_run_there(self) -> None:
        """What may call it is not followed (`trap`, `time`, `export -f`): its body counts as run at that command."""
        for caller in ("trap lint EXIT", "time lint", "export -f lint"):
            files = {**PYTHON, **_LIB, **_workflow({"run": f". ci/lib.sh\n{caller}"})}
            self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""}, caller)
        files = {**PYTHON, **_LIB, **_workflow({"run": ". ci/lib.sh\ntrap lint EXIT || true"})}
        self.assertEqual(_advisory(files), {"ruff check": "|| true", "ruff format": "|| true"})

    def test_a_command_named_at_run_time_may_call_any_sourced_function(self) -> None:
        for caller in ('"$@"', '"cmd_$1"'):
            files = {**PYTHON, **_LIB, "ci/run.sh": f". ci/lib.sh\n{caller}\n", **_workflow({"run": "ci/run.sh lint"})}
            self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""}, caller)

    def test_a_function_named_to_a_command_calls_the_shell_s_others(self) -> None:
        lib = {"ci/lib.sh": "all() {\n  lint\n}\n" + _LIB["ci/lib.sh"]}
        files = {**PYTHON, **lib, **_workflow({"run": ". ci/lib.sh\ntrap all EXIT"})}
        self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""})

    def test_functions_with_run_time_commands_of_their_own_end(self) -> None:
        """A body never runs itself again, so each is followed once."""
        lib = "".join(f'f{index}() {{ "$@"; echo {index}; }}\n' for index in range(8))
        files = {**PYTHON, "ci/lib.sh": lib, **_workflow({"run": '. ci/lib.sh\n"$@"'})}
        with temp_project(files) as root:
            echoed = [found.argv for found in make_context(root).facts.of(Command) if found.argv[:1] == ("echo",)]
        self.assertEqual(sorted(echoed), [("echo", str(index)) for index in range(8)])

    def test_sourced_calls_are_followed_up_to_a_budget_for_the_shell(self) -> None:
        """Each of 20 sourced functions calls the next twice; past `SHELL_CALLS` a call is noted as not followed."""
        lib = "".join(f"f{index}() {{\n  f{index + 1}\n  f{index + 1}\n}}\n" for index in range(20))
        files = {**PYTHON, "ci/lib.sh": lib + "f20() {\n  ruff check .\n}\n", **_workflow({"run": ". ci/lib.sh\nf0"})}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertLess(len(facts.of(Command)), 4 * SHELL_CALLS)
        noted = {(found.subject, found.reason) for found in facts.of(Unknown) if "function" in found.reason}
        reason = f"its shell's function calls are followed {SHELL_CALLS} times at most"
        self.assertEqual({reason for _subject, reason in noted}, {reason})
        self.assertIn(("the command 'f20'", reason), noted)

    def test_a_shell_follows_exactly_its_budget_of_sourced_calls(self) -> None:
        lib = {"ci/lib.sh": "one() {\n  ruff check .\n}\n"}
        for calls, unknown in ((SHELL_CALLS, 0), (SHELL_CALLS + 1, 1)):
            with temp_project({**PYTHON, **lib, **_workflow({"run": ". ci/lib.sh\n" + "one\n" * calls})}) as root:
                facts = make_context(root).facts
            ruff = [found for found in facts.of(Command) if found.argv[:1] == ("ruff",)]
            self.assertEqual(len(ruff), SHELL_CALLS, calls)
            self.assertEqual(len([found for found in facts.of(Unknown) if "function" in found.reason]), unknown, calls)

    def test_a_new_shell_has_none_of_the_caller_s_functions(self) -> None:
        files = {**PYTHON, **_LIB, "ci/run.sh": "lint\n", **_workflow({"run": "source ci/lib.sh\nbash ci/run.sh"})}
        self.assertEqual(_advisory(files), {})

    def test_a_sourced_script_s_own_calls_and_one_it_sources_are_followed(self) -> None:
        files = {
            **PYTHON,
            **_LIB,
            "ci/all.sh": "source ci/lib.sh\ncheck() {\n  lint\n}\n",
            **_workflow({"run": "source ci/all.sh\ncheck"}),
        }
        self.assertEqual(_advisory(files), {"ruff check": "", "ruff format": ""})


class SharedShellTests(unittest.TestCase):
    """Upstream #804: items a CI runs in one shell share its functions, sourced or defined; items in shells of their
    own do not."""

    def test_a_gitlab_job_s_before_script_and_script_are_one_shell(self) -> None:
        sourced = {".gitlab-ci.yml": "lint:\n  before_script:\n    - source ci/lib.sh\n  script:\n    - lint\n"}
        self.assertEqual(_advisory({**PYTHON, **_LIB, **sourced}), {"ruff check": "", "ruff format": ""})
        defined = "lint:\n  before_script:\n    - 'check() { ruff check .; }'\n  script:\n    - check\n"
        self.assertEqual(_advisory({**PYTHON, ".gitlab-ci.yml": defined}), {"ruff check": ""})

    def test_gitlab_s_after_script_is_a_shell_of_its_own(self) -> None:
        files = {".gitlab-ci.yml": "lint:\n  script:\n    - source ci/lib.sh\n  after_script:\n    - lint\n"}
        self.assertEqual(_advisory({**PYTHON, **_LIB, **files}), {})

    def test_a_travis_job_is_one_shell(self) -> None:
        files = {".travis.yml": "language: python\nbefore_install:\n  - source ci/lib.sh\nscript:\n  - lint\n"}
        self.assertEqual(set(_advisory({**PYTHON, **_LIB, **files})), {"ruff check", "ruff format"})

    def test_an_appveyor_build_is_one_shell(self) -> None:
        files = {"appveyor.yml": "image: Ubuntu\ninstall:\n  - sh: source ci/lib.sh\ntest_script:\n  - sh: lint\n"}
        self.assertEqual(set(_advisory({**PYTHON, **_LIB, **files})), {"ruff check", "ruff format"})

    def test_each_step_or_command_of_its_own_shell_has_none_of_another_s(self) -> None:
        """A GitHub step, a Read the Docs build command."""
        steps = _workflow({"run": "source ci/lib.sh"}, {"run": "lint"})
        rtd = {
            ".readthedocs.yaml": "version: 2\nbuild:\n  os: ubuntu-22.04\n"
            "  commands:\n    - source ci/lib.sh\n    - lint\n"
        }
        for files in (steps, rtd):
            with self.subTest(files=sorted(files)):
                self.assertEqual(_advisory({**PYTHON, **_LIB, **files}), {})


def _placed(files: Mapping[str, str]) -> list[tuple[object, ...]]:
    """Each command of a project of `files` with where it is written, its job, its shell and its environment."""
    return [
        (" ".join(found.argv), found.origin.at, found.job, found.shell, dict(found.env))
        for found in project_facts(files).of(Command)
    ]


class CommandShellTests(unittest.TestCase):
    """Each CI's commands name the POSIX shell their job's scripts share, or none (`Command.shell`, upstream #804)."""

    def test_a_travis_command_runs_in_its_job_s_shell(self) -> None:
        travis = (
            "language: python\nenv: TOOL=ruff\nscript:\n  - make\n"
            "jobs:\n  include:\n    - script:\n        - ninja\n    - name: x\n"
        )
        env = {"TOOL": "ruff"}
        self.assertEqual(
            _placed({".travis.yml": travis}),
            [
                ("make", ("script", 0), ".travis.yml[0]", ".travis.yml[0]", env),
                ("ninja", ("jobs", "include", 0, "script", 0), ".travis.yml[1]", ".travis.yml[1]", env),
                ("make", ("script", 0), ".travis.yml[2]", ".travis.yml[2]", env),
            ],
        )

    def test_travis_s_shell_has_neither_errexit_nor_pipefail(self) -> None:
        script = "script:\n  - ruff check . | tee log\n  - ruff format --check . ; echo done\n"
        self.assertEqual(
            _advisory({**PYTHON, ".travis.yml": f"language: python\n{script}"}),
            {
                "ruff check": "piped into tee without pipefail",
                "ruff format": "followed by other commands without set -e",
            },
        )

    def test_a_gitlab_script_and_its_after_script_are_two_posix_shells(self) -> None:
        gitlab = (
            "lint:\n  variables:\n    A: b\n"
            "  script:\n    - if true; then make; fi\n  after_script:\n    - if true; then ninja; fi\n"
        )
        job, env = ".gitlab-ci.yml:lint", {"A": "b"}
        self.assertEqual(
            _placed({".gitlab-ci.yml": gitlab}),
            [
                ("true", ("lint", "script", 0), job, job, env),
                ("make", ("lint", "script", 0), job, job, env),
                ("true", ("lint", "after_script", 0), job, f"{job} after_script", env),
                ("ninja", ("lint", "after_script", 0), job, f"{job} after_script", env),
            ],
        )

    def test_a_gitlab_job_on_windows_is_powershell_in_no_shared_shell(self) -> None:
        gitlab = (
            "lint:\n  tags: [windows]\n  variables:\n    A: b\n"
            "  script:\n    - if ($x) { make }\n  after_script:\n    - if ($x) { ninja }\n"
        )
        job, env = ".gitlab-ci.yml:lint", {"A": "b"}
        self.assertEqual(
            _placed({".gitlab-ci.yml": gitlab}),
            [
                ("$x", ("lint", "script", 0), job, "", env),
                ("make", ("lint", "script", 0), job, "", env),
                ("$x", ("lint", "after_script", 0), job, "", env),
                ("ninja", ("lint", "after_script", 0), job, "", env),
            ],
        )

    def test_gitlab_s_powershell_is_not_judged(self) -> None:
        gitlab = "lint:\n  tags: [windows]\n  script:\n    - 'ruff check . &'\n"
        self.assertEqual(_advisory({**PYTHON, ".gitlab-ci.yml": gitlab}), {"ruff check": ""})

    def test_an_appveyor_sh_line_runs_in_the_build_s_shell_and_a_ps_line_in_none(self) -> None:
        appveyor = "image: Ubuntu\nenvironment:\n  A: b\ntest_script:\n  - sh: make\n  - ps: if ($x) { ninja }\n"
        env = {"A": "b"}
        self.assertEqual(
            _placed({"appveyor.yml": appveyor}),
            [
                ("make", ("test_script", 0), "appveyor.yml", "appveyor.yml", env),
                ("$x", ("test_script", 1), "appveyor.yml", "", env),
                ("ninja", ("test_script", 1), "appveyor.yml", "", env),
            ],
        )

    def test_a_step_in_a_shell_of_its_own_records_no_functions_to_share(self) -> None:
        defines = _workflow({"run": "check() { ruff check .; }\ncheck"})
        self.assertEqual(project_facts({**PYTHON, **defines}).of(ShellFunctions), ())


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
