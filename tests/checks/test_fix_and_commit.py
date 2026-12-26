"""Fix mode with a commit step (#728): the fix counts when it lands in the change or its failure fails the job."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from typing import ClassVar

from project_validator.checks.code_formatting import code_formatting
from project_validator.core import Result, Status
from project_validator.ecosystems.ruby import RUBY
from project_validator.facts import CiTriggers, Facts
from project_validator.facts.formatting import formatted
from project_validator.facts.tools import Run, ToolRun
from project_validator.questions.formatting import formatting
from tests.support import (
    GITHUB_WORKFLOW,
    ci_running,
    command,
    github_job,
    make_context,
    run_as,
    run_check,
    run_in_every_layout,
    temp_project,
)

type Step = Mapping[str, object]

PASSED = Result.passed(".clang-format is defined and CI runs clang-format")
HINT = "consider a CI job that runs clang-format --dry-run -Werror"
REWRITES = "CI runs clang-format but only to rewrite files; nothing fails when they are not formatted"
LATE = "clang-format runs only after merge"
UNLANDED = "clang-format's fixes do not land in the change: {}"
NO_BRANCH = "on a pull request {} has no branch to push to"
PUSH_FAILS = NO_BRANCH + ", so its failed push is what fails the job"
LAND_HINT = "to land them, check out the pull request's branch (actions/checkout with `ref: ${{ github.head_ref }}`)"
HEAD = "${{ github.head_ref }}"

PULL_REQUEST: object = ["pull_request"]
MERGED: dict[str, object] = {"push": {"branches": ["main"]}}
CHECKOUT: Step = {"uses": "actions/checkout@v4"}
HEAD_CHECKOUT: Step = {"uses": "actions/checkout@v4", "with": {"ref": HEAD}}
# The C and C++ layouts' sources (`src/main.c`, `src/main.cpp`); with `-i` a flag, the glob names them (#757).
FIX: Step = {"run": "clang-format -i src/*.c*"}
ADD_AND_COMMIT = "EndBug/add-and-commit@{}"
AUTO_COMMIT = "stefanzweifel/git-auto-commit-action@{}"
PINNED = "0d3d3bd7e4a5a8d5b3f8e9b1b2c3d4e5f6a7b8c9"


def _job(on: object, *steps: Step) -> dict[str, str]:
    """A project whose one GitHub job, run `on` those events, runs `steps`."""
    workflow = {"on": on, "jobs": {"format": {"runs-on": "ubuntu-latest", "steps": list(steps)}}}
    return {".clang-format": "BasedOnStyle: LLVM\n", GITHUB_WORKFLOW: json.dumps(workflow)}


def _fixed(on: object, *steps: Step, checkout: Step = CHECKOUT) -> dict[str, str]:
    """A job that checks out, rewrites the files with clang-format and runs `steps`."""
    return _job(on, checkout, FIX, *steps)


def _counted(step: str) -> Result:
    """Formatting enforced by a commit step's failure alone."""
    return Result.passed(PASSED.message, UNLANDED.format(PUSH_FAILS.format(step)), LAND_HINT)


def _thrown_away(why: str) -> Result:
    return Result.failed(REWRITES, UNLANDED.format(why), HINT)


class FormatActionTests(unittest.TestCase):
    ACTION = "DoozyX/clang-format-lint-action@v0.20"

    def _run(self, inputs: Mapping[str, object]) -> Result:
        step = {"uses": self.ACTION, "with": {"source": ".", **inputs}}
        return run_in_every_layout(self, code_formatting, _job(PULL_REQUEST, CHECKOUT, step))

    def test_it_checks_unless_told_to_rewrite_in_place(self) -> None:
        for inputs in ({}, {"inplace": False}, {"inplace": "no"}):
            with self.subTest(inputs=inputs):
                self.assertEqual(self._run(inputs), PASSED)

    def test_in_place_it_rewrites_the_files_and_fails_on_none(self) -> None:
        # Its script reads the input with `strtobool`.
        for value in (True, "True", "yes", "y", "t", "on", "1"):
            with self.subTest(value=value):
                self.assertEqual(self._run({"inplace": value}), Result.failed(REWRITES, HINT))


class LandedFixTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, code_formatting, files)

    def test_an_action_that_picks_the_pull_request_s_branch_lands_the_fix(self) -> None:
        picking = (
            *(ADD_AND_COMMIT.format(version) for version in ("v4", "v5.1.0", "v7")),
            *(AUTO_COMMIT.format(version) for version in ("v4", "v5", "v7.0.0", PINNED)),
        )
        for uses in picking:
            with self.subTest(uses=uses):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, {"uses": uses})), PASSED)

    def test_a_step_that_names_the_branch_lands_the_fix(self) -> None:
        naming: tuple[Step, ...] = (
            {"uses": ADD_AND_COMMIT.format("v9"), "with": {"new_branch": HEAD}},
            {"uses": ADD_AND_COMMIT.format("v3"), "with": {"ref": HEAD}},
            {"uses": AUTO_COMMIT.format("v3"), "with": {"branch": HEAD}},
            {"run": f"git commit -am Format\ngit push origin HEAD:{HEAD}"},
            {"run": f"git commit -am Format && git push --force origin {HEAD}"},
        )
        for step in naming:
            with self.subTest(step=step):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, step)), PASSED)

    def test_a_checkout_of_the_pull_request_s_branch_lands_the_fix(self) -> None:
        for step in ({"uses": ADD_AND_COMMIT.format("v9")}, {"run": "git commit -am Format && git push"}):
            with self.subTest(step=step):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, step, checkout=HEAD_CHECKOUT)), PASSED)

    def test_a_push_to_any_branch_runs_the_job_on_the_change_s_own_branch(self) -> None:
        step = {"uses": ADD_AND_COMMIT.format("v9")}
        for on in (["push", "pull_request"], {"push": {"branches-ignore": ["main"]}, "pull_request": {}}):
            with self.subTest(on=on):
                self.assertEqual(self._run(_fixed(on, step)), PASSED)

    def test_a_pull_request_judged_from_the_base_branch_checks_out_a_branch(self) -> None:
        # `pull_request_target` checks out the base branch: what is pushed there is not judged, and the run checks no
        # change, so it cannot gate (#805).
        step = {"uses": ADD_AND_COMMIT.format("v9")}
        found = self._run(_fixed(["pull_request_target"], step))
        self.assertEqual(found.message, "clang-format runs on pull_request_target without the pull request's code")
        self.assertFalse([detail for detail in found.details if "commit" in str(detail)])

    def test_autofix_ci_lands_the_fix(self) -> None:
        # Its app commits the fixes to the pull request, whatever is checked out (upstream #731).
        for uses in ("autofix-ci/action@v1", f"autofix-ci/action@{PINNED}"):
            with self.subTest(uses=uses):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, {"uses": uses})), PASSED)

    def test_a_commit_pushed_by_a_push_action_counts(self) -> None:
        steps: tuple[Step, ...] = ({"run": "git commit -am Format"}, {"uses": "ad-m/github-push-action@master"})
        self.assertEqual(self._run(_fixed(PULL_REQUEST, *steps)), PASSED)

    def test_a_step_that_lands_the_fix_counts_though_it_cannot_fail(self) -> None:
        step = {"uses": ADD_AND_COMMIT.format("v7"), "continue-on-error": True}
        self.assertEqual(self._run(_fixed(PULL_REQUEST, step)), PASSED)


class UnlandedFixTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, code_formatting, files)

    def test_a_push_of_no_branch_counts_by_failing_the_job_and_says_so(self) -> None:
        pushing = (
            *(ADD_AND_COMMIT.format(version) for version in ("v3", "v8", "v8.0.0", "v9", "v11.1.1", PINNED)),
            AUTO_COMMIT.format("v3"),
        )
        for uses in pushing:
            with self.subTest(uses=uses):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, {"uses": uses})), _counted(uses))
        for pushed in ("git push", "git push --force origin", "git push origin HEAD"):
            with self.subTest(pushed=pushed):
                step = {"run": f"git commit -am Format && {pushed}"}
                self.assertEqual(self._run(_fixed(PULL_REQUEST, step)), _counted("`git push`"))

    def test_an_empty_input_names_no_branch(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        step = {"uses": uses, "with": {"new_branch": "", "message": "Format"}}
        self.assertEqual(self._run(_fixed(PULL_REQUEST, step)), _counted(uses))

    def test_only_the_checkout_s_ref_says_what_is_checked_out(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        other = {"uses": "actions/setup-node@v4", "with": {"ref": HEAD}}
        self.assertEqual(self._run(_fixed(PULL_REQUEST, other, {"uses": uses})), _counted(uses))

    def test_only_the_job_s_own_workflow_and_checkout_say_what_is_checked_out(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        other = {"runs-on": "ubuntu-latest", "steps": [HEAD_CHECKOUT, {"run": "make"}]}
        files = _fixed(PULL_REQUEST, {"uses": uses})
        workflow = json.loads(files[GITHUB_WORKFLOW])
        workflow["jobs"]["build"] = other
        pushed = json.dumps({"on": ["push"], "jobs": {"build": other}})
        files = {**files, GITHUB_WORKFLOW: json.dumps(workflow), ".github/workflows/pushed.yml": pushed}
        self.assertEqual(self._run(files), _counted(uses))
        # And the other way round: another workflow's pull requests do not take this job's branch away.
        pulled = json.dumps({"on": PULL_REQUEST, "jobs": {"build": other}})
        files = {**_fixed(["push"], {"uses": uses}), ".github/workflows/pulled.yml": pulled}
        self.assertEqual(self._run(files), PASSED)

    def test_a_push_only_to_merged_branches_leaves_the_pull_request_run_on_no_branch(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        for on in ({**MERGED, "pull_request": {}}, {"push": {"tags": ["v*"]}, "pull_request": {}}):
            with self.subTest(on=on):
                self.assertEqual(self._run(_fixed(on, {"uses": uses})), _counted(uses))

    def test_a_push_that_fails_unnoticed_throws_the_fix_away(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        unnoticed: dict[str, Step] = {
            f"{NO_BRANCH.format(uses)}, and it cannot fail the job (continue-on-error)": {
                "uses": uses,
                "continue-on-error": True,
            },
            f"{NO_BRANCH.format('`git push`')}, and it cannot fail the job (|| true)": {
                "run": "git commit -am Format\ngit push || true"
            },
        }
        for why, step in unnoticed.items():
            with self.subTest(step=step):
                self.assertEqual(self._run(_fixed(PULL_REQUEST, step)), _thrown_away(why))

    def test_a_commit_that_is_never_pushed_throws_the_fix_away(self) -> None:
        result = self._run(_fixed(PULL_REQUEST, {"run": "git commit -am Format"}))
        self.assertEqual(result, _thrown_away("the job runs `git commit` but no `git push`"))

    def test_a_separate_pull_request_is_not_the_change(self) -> None:
        uses = "peter-evans/create-pull-request@v6"
        result = self._run(_fixed(PULL_REQUEST, {"uses": uses}))
        self.assertEqual(result, _thrown_away(f"{uses} opens a separate pull request"))

    def test_nothing_is_said_of_fixes_where_the_job_fails_on_the_diff(self) -> None:
        steps: tuple[Step, ...] = ({"run": "git diff --exit-code"}, {"uses": ADD_AND_COMMIT.format("v9")})
        self.assertEqual(self._run(_fixed(PULL_REQUEST, *steps)), PASSED)

    def test_nothing_is_said_of_fixes_where_a_step_fails_on_the_diff_it_was_shown(self) -> None:
        shown = {"run": 'DIFF=$(git diff)\necho "diff=$DIFF" >> $GITHUB_OUTPUT', "id": "shown"}
        failing = {"run": "exit 1", "if": "${{ steps.shown.outputs.diff }}"}
        files = _fixed(PULL_REQUEST, shown, failing, {"run": "git commit -am Format"})
        self.assertEqual(self._run(files), PASSED)

    def test_a_shown_diff_beside_a_commit_never_pushed_enforces_nothing(self) -> None:
        files = _fixed(PULL_REQUEST, {"run": "git diff"}, {"run": "git commit -am Format"})
        self.assertEqual(self._run(files), _thrown_away("the job runs `git commit` but no `git push`"))

    def test_nothing_is_said_of_fixes_where_another_step_of_the_job_lands_them(self) -> None:
        steps: tuple[Step, ...] = ({"uses": ADD_AND_COMMIT.format("v9")}, {"uses": AUTO_COMMIT.format("v5")})
        self.assertEqual(self._run(_fixed(PULL_REQUEST, *steps)), PASSED)

    def test_nothing_is_said_of_fixes_where_the_formatter_only_checks(self) -> None:
        check = {"run": "clang-format --dry-run -Werror src/*.c*"}
        files = _job(PULL_REQUEST, CHECKOUT, check, {"uses": ADD_AND_COMMIT.format("v9")})
        self.assertEqual(self._run(files), PASSED)

    def test_only_the_job_s_own_steps_keep_its_fixes(self) -> None:
        # Another job's commit step, pushed commit or failing diff says nothing of this job's fixes.
        others: tuple[Step, ...] = (
            {"uses": ADD_AND_COMMIT.format("v9")},
            {"run": "git commit -am Format && git push origin HEAD:fixes"},
            {"run": "git diff --exit-code"},
        )
        for step in others:
            with self.subTest(step=step):
                files = self._with_job(_fixed(PULL_REQUEST), step)
                self.assertEqual(self._run(files), Result.failed(REWRITES, HINT))

    def test_a_step_that_fails_on_another_step_s_output_enforces_nothing_where_no_diff_is_shown(self) -> None:
        failing = {"run": "exit 1", "if": "${{ steps.tests.outputs.failed }}"}
        self.assertEqual(self._run(_fixed(PULL_REQUEST, failing)), Result.failed(REWRITES, HINT))

    def test_a_called_workflow_runs_on_its_caller_s_events(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        called = _fixed({"workflow_call": {}}, {"uses": uses})
        caller = {"on": PULL_REQUEST, "jobs": {"call": {"uses": "./.github/workflows/format.yml"}}}
        files = {**called, GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/format.yml": called[GITHUB_WORKFLOW]}
        self.assertEqual(self._run(files), _counted(uses))

    def _with_job(self, files: dict[str, str], *steps: Step) -> dict[str, str]:
        """`files` with a second job, run after the first, that checks out and runs `steps`."""
        workflow = json.loads(files[GITHUB_WORKFLOW])
        workflow["jobs"]["second"] = {"runs-on": "ubuntu-latest", "steps": [CHECKOUT, *steps]}
        return {**files, GITHUB_WORKFLOW: json.dumps(workflow)}

    def test_a_job_that_only_rewrites_takes_nothing_from_the_job_that_enforces(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        files = self._with_job(_fixed(PULL_REQUEST, {"uses": uses}), FIX)
        self.assertEqual(self._run(files), _counted(uses))

    def test_of_several_reasons_the_first_job_s_is_given(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        files = self._with_job(_fixed(PULL_REQUEST, {"uses": uses}), FIX, {"run": "git commit -am Format && git push"})
        self.assertEqual(self._run(files), _counted(uses))

    def test_nothing_is_said_where_another_job_enforces_the_formatting(self) -> None:
        check = {"run": "clang-format --dry-run -Werror src/*.c*"}
        files = self._with_job(_fixed(PULL_REQUEST, {"uses": ADD_AND_COMMIT.format("v9")}), check)
        self.assertEqual(self._run(files), PASSED)


class AfterMergeTests(unittest.TestCase):
    """After merge a fix warns as a check does: the job runs on the branch it pushes to."""

    def _run(self, *steps: Step) -> Result:
        return run_in_every_layout(self, code_formatting, _fixed(MERGED, *steps))

    def test_a_fix_committed_after_merge_warns(self) -> None:
        for step in ({"uses": ADD_AND_COMMIT.format("v9")}, {"run": "git commit -am Format && git push"}):
            with self.subTest(step=step):
                result = self._run(step)
                self.assertEqual((result.status, result.message), (Status.WARN, LATE))

    def test_a_fix_whose_diff_fails_the_job_after_merge_warns(self) -> None:
        result = self._run({"run": "git diff --exit-code"})
        self.assertEqual((result.status, result.message), (Status.WARN, LATE))

    def test_late_or_not_a_fix_that_is_kept_enforces_and_one_that_is_not_only_rewrites(self) -> None:
        kept: tuple[Step, ...] = ({"run": "git diff --exit-code"}, {"uses": ADD_AND_COMMIT.format("v9")})
        for on in (MERGED, {"pull_request": {"types": ["labeled"]}}):
            for step, level in (*((step, "check") for step in kept), ({"run": "git diff"}, "apply")):
                files = {**_fixed(on, step), "src/main.cpp": "int main() { return 0; }\n"}
                with self.subTest(on=on, step=step), temp_project(files) as root:
                    [run] = make_context(root).facts.of(ToolRun)
                    self.assertEqual(set(run.provides["format"]), {level})


class CombinedToolTests(unittest.TestCase):
    def test_a_tool_that_also_lints_says_why_its_fixes_do_not_land(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        files = _job(PULL_REQUEST, CHECKOUT, {"run": "rubocop -A"}, {"uses": uses})
        result = run_as(self, code_formatting, files, RUBY)
        self.assertEqual(result.status, Status.PASS, result)
        self.assertEqual(
            result.details, ("RuboCop's fixes do not land in the change: " + PUSH_FAILS.format(uses), LAND_HINT)
        )


class TriggerTests(unittest.TestCase):
    def _any_branch(self, on: object) -> bool:
        with temp_project(_job(on, CHECKOUT)) as root:
            [triggers] = make_context(root).facts.of(CiTriggers)
        return triggers.any_branch

    def test_a_push_to_any_branch_checks_out_the_change_s_own_branch(self) -> None:
        for on in ("push", ["push", "pull_request"], {"push": {"branches": ["**"]}}, {"push": {"paths": ["src/**"]}}):
            with self.subTest(on=on):
                self.assertTrue(self._any_branch(on))

    def test_other_triggers_and_pushes_to_merged_branches_do_not(self) -> None:
        for on in ("pull_request", ["pull_request", "schedule"], MERGED, {"push": {"tags": ["v*"]}}):
            with self.subTest(on=on):
                self.assertFalse(self._any_branch(on))

    def test_the_fact_says_where_the_triggers_are_and_whose(self) -> None:
        with temp_project(_job(MERGED, CHECKOUT)) as root:
            [triggers] = make_context(root).facts.of(CiTriggers)
        found = (triggers.origin.path, triggers.origin.at, triggers.provider, triggers.events)
        self.assertEqual(found, (GITHUB_WORKFLOW, ("on",), "GitHub Actions", ("push",)))

    def test_a_workflow_written_in_yaml_reads_the_same(self) -> None:
        # YAML 1.1 reads a bare `on` as true.
        jobs = "jobs:\n  format:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
        for on, any_branch in (("on:\n  push:\n    branches: [main]\n", False), ("on:\n  push:\n", True)):
            with self.subTest(on=on), temp_project({GITHUB_WORKFLOW: on + jobs}) as root:
                [triggers] = make_context(root).facts.of(CiTriggers)
                self.assertEqual(triggers.any_branch, any_branch)


class LateRewriteTests(unittest.TestCase):
    """A formatter that only rewrites files enforces nothing, after merge as before it (upstream #730)."""

    REWRITES = Result.failed(REWRITES, HINT)
    SCHEDULED: object = {"schedule": [{"cron": "0 3 * * 1"}]}

    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, code_formatting, files)

    def test_a_rewrite_after_merge_fails_as_one_before_merge_does(self) -> None:
        for on in (PULL_REQUEST, MERGED, self.SCHEDULED):
            with self.subTest(on=on):
                self.assertEqual(self._run(_fixed(on)), self.REWRITES)

    def test_it_does_so_whatever_the_sources_hold(self) -> None:
        # With lines to count, it was said to reach none of the code.
        files = {**_fixed(MERGED), "src/main.cpp": "int main() { return 0; }\n"}
        self.assertEqual(run_check(code_formatting, files), self.REWRITES)

    def test_a_rewrite_that_cannot_fail_the_job_fails_as_a_rewrite(self) -> None:
        files = _job(PULL_REQUEST, CHECKOUT, {**FIX, "continue-on-error": True})
        self.assertEqual(self._run(files), self.REWRITES)

    def test_a_check_after_merge_adds_nothing_to_one_that_gates(self) -> None:
        # With no formatting defined the gating check fails; the late run of the same tool does not turn that into
        # a warning.
        check = {"run": "clang-format --dry-run -Werror src/*.c*"}
        files = {
            **_job(PULL_REQUEST, CHECKOUT, check),
            ".github/workflows/late.yml": _job(MERGED, check)[GITHUB_WORKFLOW],
        }
        del files[".clang-format"]
        expected = Result.failed("no clang-format configuration found; formatting is not defined", HINT)
        self.assertEqual(self._run(files), expected)

    def test_a_rewrite_only_developers_run_is_no_rewrite_of_cis(self) -> None:
        local = {"Makefile": "format:\n\tclang-format -i src/*.c*\n", "src/main.cpp": "int main() { return 0; }\n"}
        files = {**_job(PULL_REQUEST, CHECKOUT), **local}
        message = "clang-format runs only from make format (Makefile), which CI never runs"
        self.assertEqual(run_check(code_formatting, files).message, message)

    def test_a_check_only_developers_run_is_no_news_where_ci_rewrites(self) -> None:
        local = {"Makefile": "format:\n\tclang-format --dry-run -Werror src/*.c*\n", **SeveralToolsTests.SOURCES}
        self.assertEqual(run_check(code_formatting, {**_fixed(PULL_REQUEST), **local}), Result.failed(REWRITES, HINT))

    def test_a_check_after_merge_still_warns_beside_a_rewrite(self) -> None:
        check = {"run": "clang-format --dry-run -Werror src/*.c*"}
        late = _fixed(MERGED, check)
        # Also where the rewrite runs before merge, in a workflow of its own.
        early = {**_job(MERGED, CHECKOUT, check), ".github/workflows/fix.yml": _fixed(PULL_REQUEST)[GITHUB_WORKFLOW]}
        for files in (late, early):
            with self.subTest(files=files):
                result = self._run(files)
                self.assertEqual((result.status, result.message), (Status.WARN, LATE))


class FormattedRunTests(unittest.TestCase):
    """What a formatter's run carries besides its level: the settings it read, and whether it was guessed."""

    COMMAND = command("clang-format --dry-run -Werror src/main.cpp")

    def _carried(self, run: Run | None) -> tuple[tuple[str, ...], bool]:
        self.assertIsNotNone(run)
        return (run.read, run.heuristic) if run else ((), False)

    def test_a_run_reads_what_it_is_given_and_is_no_guess_unless_said(self) -> None:
        run = formatted(self.COMMAND, Facts(), checks=True, read=(".clang-format",))
        self.assertEqual(self._carried(run), ((".clang-format",), False))

    def test_a_guessed_run_says_so(self) -> None:
        run = formatted(self.COMMAND, Facts(), checks=True, heuristic=True)
        self.assertEqual(self._carried(run), ((), True))


class SeveralToolsTests(unittest.TestCase):
    """What the result says where several formatters run, or none can be read."""

    SOURCES: ClassVar[dict[str, str]] = {
        "src/main.cpp": "int main() { return 0; }\n",
        ".clang-format": "Language: Cpp\n",
    }

    def test_each_tool_that_enforces_is_named(self) -> None:
        steps = ("clang-format --dry-run -Werror src/main.cpp", "astyle src/main.cpp", "git diff --exit-code")
        files = {**self.SOURCES, ".astylerc": "--style=google\n", **github_job("x", *steps)}
        expected = Result.passed(".clang-format, .astylerc is defined and CI runs clang-format, astyle")
        self.assertEqual(run_check(code_formatting, files), expected)

    def test_each_tool_that_only_rewrites_is_named(self) -> None:
        files = {**self.SOURCES, **github_job("x", "clang-format -i src/main.cpp", "astyle src/main.cpp")}
        message = "CI runs clang-format, astyle but only to rewrite files; nothing fails when they are not formatted"
        self.assertEqual(run_check(code_formatting, files), Result.failed(message, HINT))

    def test_an_unknown_answer_says_what_to_run(self) -> None:
        result = run_check(code_formatting, {**self.SOURCES, **ci_running("Jenkins", "echo lint")})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn(HINT, result.details)


class FormatAnswerTests(unittest.TestCase):
    def _answer(self, files: dict[str, str]) -> dict[str, object]:
        with temp_project({**files, "src/main.cpp": "int main() { return 0; }\n"}) as root:
            [answer] = formatting("C++", make_context(root).facts).units
        return answer.as_dict()

    def test_the_answer_says_why_a_tool_s_fixes_do_not_land(self) -> None:
        uses = ADD_AND_COMMIT.format("v9")
        answer = self._answer(_fixed(PULL_REQUEST, {"uses": uses}))
        self.assertEqual(answer["unlanded"], {"clang-format": PUSH_FAILS.format(uses)})

    def test_the_answer_says_nothing_of_fixes_that_land(self) -> None:
        self.assertNotIn("unlanded", self._answer(_fixed(PULL_REQUEST, {"uses": ADD_AND_COMMIT.format("v7")})))

    def test_the_answer_about_auxiliary_code_reads_that_code_s_runs(self) -> None:
        """Runs in code named auxiliary are left out of the product's answer, not of its own."""
        uses = ADD_AND_COMMIT.format("v9")
        sources = {"src/main.cpp": "int main() { return 0; }\n", "scripts/gen.py": "print(1)\n"}
        fixed = _job(PULL_REQUEST, CHECKOUT, {"run": "black scripts"}, {"uses": uses})
        late = _job(MERGED, CHECKOUT, {"run": "black --check scripts"})
        with temp_project({**sources, **fixed}) as root:
            [answer] = formatting("Python", make_context(root, auxiliary=("python",)).facts).units
        self.assertEqual((answer.unlanded, answer.reach), ((("black", PUSH_FAILS.format(uses)),), None))
        with temp_project({**sources, **late}) as root:
            [answer] = formatting("Python", make_context(root, auxiliary=("python",)).facts).units
        self.assertEqual(answer.advisory, (("black", "it runs only after merge (on: push)"),))
        # Before merge nothing reaches the scripts; the run after merge reaches them all.
        self.assertEqual((answer.reach and answer.reach.share, answer.late_reach), (0.0, None))


if __name__ == "__main__":
    unittest.main()
