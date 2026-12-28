from __future__ import annotations

import json
import unittest

from project_validator.checks.ci_present import ADD_CI, ci_present
from project_validator.core import Options, Result, Status
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    PROJECT_LAYOUTS,
    WELL_CONFIGURED,
    ci_running,
    github_steps,
    make_context,
    run_in_every_layout,
    temp_project,
)


class CiPresentTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS)

    def test_applies_to_every_language(self) -> None:
        self.assertEqual(ci_present.languages, frozenset())

    def test_passes_with_ci(self) -> None:
        result = self._run(WELL_CONFIGURED)
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("GitHub Actions", result.message)

    def test_pre_commit_ci_is_a_pre_commit_configuration_with_a_ci_section(self) -> None:
        badge = "[![pre-commit.ci](https://results.pre-commit.ci/badge/github/o/r/main.svg)](https://results.pre-commit.ci)\n"
        configured = self._run(
            {".pre-commit-config.yaml": "ci:\n  autofix_prs: false\nrepos: []\n", "README.md": badge}
        )
        self.assertEqual(configured.message, "CI configuration found for pre-commit.ci")
        # Without a ci: section the hooks run locally, by hand (#931).
        for text in ("repos: []\n", "ci: ["):
            with self.subTest(text=text):
                local = self._run({".pre-commit-config.yaml": text})
                self.assertEqual((local.status, local.causes), (Status.FAIL, ("by-hand",)))
                self.assertIn("pre-commit run --all-files", local.message)

    def test_passes_with_every_ci_provider_unknowns_allowed(self) -> None:
        allowed = Options(allow_unknown=True)
        for provider, path in CI_FILES.items():
            with self.subTest(ci=provider):
                result = run_in_every_layout(
                    self, ci_present, ci_running(provider, "make test"), PROJECT_LAYOUTS, allowed
                )
                self.assertEqual(result.status, Status.PASS)
                self.assertEqual(result.message, f"CI configuration found for {provider}")
                self.assertEqual(result.details[0], path)

    def test_ci_that_runs_no_build_test_or_check_step_is_none(self) -> None:
        """A placeholder workflow that only checks out and echoes is no CI (upstream #480)."""
        placeholder = github_steps("uses: actions/checkout@v4", "run: echo building", "run: true", "run: :")
        self.assertEqual(
            self._run(placeholder),
            Result.failed(
                "the CI (GitHub Actions) runs no build, test or check step, only :, actions/checkout, echo, true: "
                "a placeholder is no CI",
                ".github/workflows/ci.yml",
            ),
        )
        self.assertEqual(
            self._run({".github/workflows/ci.yml": "on: push\njobs: {}\n"}).message,
            "the CI (GitHub Actions) runs no build, test or check step: a placeholder is no CI",
        )
        # A called workflow's steps are its caller's.
        called = {
            ".github/workflows/ci.yml": "on: push\njobs:\n  call:\n    uses: ./.github/workflows/reuse.yml\n",
            ".github/workflows/reuse.yml": "on: workflow_call\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - uses: actions/checkout@v4\n",
        }
        self.assertIn("only actions/checkout: a placeholder is no CI", self._run(called).message)
        # An action is named by what comes before its ref's first `@`.
        self.assertEqual(self._run(github_steps("uses: actions/checkout@v4@x")).status, Status.FAIL)

    def test_ci_of_setup_and_listing_steps_only_is_none(self) -> None:
        """Checking out, setting up a toolchain, caching and inspecting the runner build nothing (upstream #584)."""
        setup = github_steps(
            "uses: actions/checkout@v4",
            "uses: actions/setup-python@v5",
            "uses: astral-sh/setup-uv@v6",
            "uses: actions/cache@v4",
            "run: ls -la",
            "run: python --version",
            "run: env",
        )
        self.assertEqual(
            self._run(setup).message,
            "the CI (GitHub Actions) runs no build, test or check step, only actions/cache, actions/checkout, "
            "actions/setup-python, astral-sh/setup-uv, env, ls, python: a placeholder is no CI",
        )

    def test_one_step_that_does_work_is_ci(self) -> None:
        for step in (
            "run: make test",
            "uses: github/codeql-action/analyze@v3",
            "uses: ./.github/actions/build",
            "run: python -m pytest",
            "run: python --version --verbose",
        ):
            with self.subTest(step=step):
                result = self._run(github_steps("uses: actions/checkout@v4", "run: echo building", step))
                self.assertEqual(result.status, Status.PASS)

    def test_a_placeholder_beside_a_step_not_read_is_unknown_and_a_step_that_works_still_passes(self) -> None:
        """A step not read may be a build; it never undoes one (docs/rules.md section 1, rule 2)."""
        unread = "run: ${{ inputs.command }}"
        with temp_project({**BARE_PROJECT, **github_steps("run: echo building", unread)}) as root:
            result = ci_present.run(make_context(root))
            allowed = ci_present.run(make_context(root, Options(allow_unknown=True)))
        asks = "whether the CI (GitHub Actions) runs a build, test or check step is unknown"
        self.assertEqual((result.status, result.message.startswith(asks)), (Status.UNKNOWN, True))
        self.assertEqual(allowed.status, Status.FAIL)
        with temp_project({**BARE_PROJECT, **github_steps("run: make test", unread)}) as root:
            self.assertEqual(ci_present.run(make_context(root)).status, Status.PASS)

    def test_a_job_not_read_beside_a_placeholder_is_unknown_and_a_matrix_not_read_is_not(self) -> None:
        """A job not read may build; a matrix only says where the same steps run."""
        placeholder = {"runs-on": "ubuntu-latest", "steps": [{"run": "echo building"}]}
        remote = {"uses": "org/repo/.github/workflows/x.yml@v1"}
        computed = {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": "${{ fromJSON(needs.p.outputs.m) }}"}}
        for job, status in ((remote, Status.UNKNOWN), ({**placeholder, **computed}, Status.FAIL)):
            jobs = {"a": placeholder, "b": job}
            files = {**BARE_PROJECT, ".github/workflows/ci.yml": json.dumps({"on": "push", "jobs": jobs})}
            with self.subTest(status=status):
                self.assertEqual(self._run(files).status, status)

    def test_fails_without_ci_and_lists_what_was_searched(self) -> None:
        result = self._run(BARE_PROJECT)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("GitLab CI", result.message)

    def test_fails_when_its_only_ci_is_defunct(self) -> None:
        """A CI that no longer runs is no CI: a .travis.yml whose README shows only a travis-ci.org badge."""
        files = {
            ".travis.yml": "language: cpp\n",
            "README.md": "[![b](https://travis-ci.org/o/r.svg)](https://travis-ci.org/o/r)\n",
        }
        with temp_project(files) as root:
            result = ci_present.run(make_context(root))
        self.assertEqual(
            result,
            Result.failed("only defunct CI configuration found: Travis CI (.travis.yml); see ci-current", ADD_CI),
        )

    def test_a_shut_down_service_s_file_is_named_with_the_defunct_ci_and_its_badge_alone_is_not(self) -> None:
        """#716: LGTM.com left a file in one project and only a badge in the other."""
        travis = {".travis.yml": "language: cpp\n"}
        org, lgtm = "![b](https://travis-ci.org/o/r.svg)\n", "![a](https://lgtm.com/projects/g/o/r/alerts/)\n"
        for files, defunct in (
            (
                {**travis, "README.md": org, ".lgtm.yml": "queries: []\n"},
                "Travis CI (.travis.yml); LGTM.com (.lgtm.yml)",
            ),
            ({**travis, "README.md": org + lgtm}, "Travis CI (.travis.yml)"),
        ):
            with self.subTest(defunct=defunct), temp_project(files) as root:
                message = ci_present.run(make_context(root)).message
                self.assertEqual(message, f"only defunct CI configuration found: {defunct}; see ci-current")


APPVEYOR_BADGE = "[![Build](https://ci.appveyor.com/api/projects/status/abc)](https://ci.appveyor.com/project/o/r)\n"


class UnprovenCiPresentTests(unittest.TestCase):
    """An outside service no README badge or history shows running is unproven: as the only CI, ci-present is UNKNOWN,
    naming it and the proof it needs (docs/rules.md section 6, #887)."""

    def _run(self, files: dict[str, str], *, allow_unknown: bool = False) -> Result:
        with temp_project(files) as root:
            return ci_present.run(make_context(root, Options(allow_unknown=allow_unknown)))

    def test_an_unproven_service_alone_is_unknown(self) -> None:
        found = [self._run(ci_running(provider, "make test")) for provider in ("Travis CI", "AppVeyor")]
        self.assertEqual([(result.status, result.causes) for result in found], [(Status.UNKNOWN, ("unproven",))] * 2)
        self.assertEqual(
            (found[1].message, found[1].details),
            (
                "whether AppVeyor runs is unknown: nothing in the repository shows it",
                (
                    "appveyor.yml: no README badge or history shows that AppVeyor runs it: AppVeyor builds a "
                    "repository only once a project is added for it on appveyor.com",
                    "pass --allow-unknown to judge only what could be read",
                ),
            ),
        )

    def test_a_badge_proves_it(self) -> None:
        result = self._run({**ci_running("AppVeyor", "make test"), "README.md": APPVEYOR_BADGE})
        self.assertEqual(result, Result.passed("CI configuration found for AppVeyor", "appveyor.yml"))

    def test_beside_ci_its_host_runs_it_decides_nothing(self) -> None:
        files = {**ci_running("AppVeyor", "make test"), **ci_running("GitHub Actions", "make test")}
        self.assertEqual(self._run(files).status, Status.PASS)

    def test_allowed_unknown_passes_saying_why(self) -> None:
        result = self._run(ci_running("AppVeyor", "make test"), allow_unknown=True)
        reason = (
            "appveyor.yml: no README badge or history shows that AppVeyor runs it: AppVeyor builds a repository only "
            "once a project is added for it on appveyor.com"
        )
        self.assertEqual(result, Result.passed("CI configuration found for AppVeyor", "appveyor.yml", reason))

    def test_several_unproven_services_are_named_together(self) -> None:
        files = {**ci_running("AppVeyor", "make test"), **ci_running("Travis CI", "make test")}
        self.assertEqual(
            self._run(files).message,
            "whether AppVeyor and Travis CI run is unknown: nothing in the repository shows it",
        )


def _workflow(on: object, run: str = "make test", name: str = "ci") -> dict[str, str]:
    steps = [{"uses": "actions/checkout@v4"}, {"run": run}]
    workflow = {"on": on, "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": steps}}}
    return {f".github/workflows/{name}.yml": json.dumps(workflow)}


class WhenCiRunsTests(unittest.TestCase):
    """CI that runs only by hand fails; only after merge warns, as for gates (docs/rules.md section 5, #917)."""

    def _run(self, on: object) -> Result:
        return run_in_every_layout(self, ci_present, _workflow(on), PROJECT_LAYOUTS)

    def test_ci_run_only_by_hand_fails(self) -> None:
        result = self._run("workflow_dispatch")
        self.assertEqual((result.status, result.causes), (Status.FAIL, ("by-hand",)))
        self.assertEqual(
            result.message,
            "CI configuration found for GitHub Actions, but it runs only by hand (on: workflow_dispatch)",
        )
        self.assertIn("run CI on every pull request or push", result.details)

    def test_ci_run_only_after_merge_warns(self) -> None:
        for on in ({"schedule": [{"cron": "0 0 * * *"}]}, {"push": {"branches": ["main"]}}):
            with self.subTest(on=on):
                result = self._run(on)
                self.assertEqual((result.status, result.causes), (Status.WARN, ("after-merge",)))
                self.assertTrue(
                    result.message.startswith("CI configuration found for GitHub Actions, but it runs only after merge")
                )

    def test_a_step_that_cannot_fail_still_runs_only_after_merge(self) -> None:
        """#917: `make test || true` on a push to main runs after merge, whatever else it says."""
        files = _workflow({"push": {"branches": ["main"]}}, "make test || true")
        result = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS)
        self.assertEqual((result.status, result.causes), (Status.WARN, ("after-merge",)))

    def test_ci_run_only_on_comments_runs_by_hand(self) -> None:
        """#917: a comment is posted by hand, and runs no change before merge."""
        result = self._run("issue_comment")
        self.assertEqual((result.status, result.causes), (Status.FAIL, ("by-hand",)))
        self.assertEqual(
            result.message, "CI configuration found for GitHub Actions, but it runs only by hand (on: issue_comment)"
        )

    def test_one_workflow_before_merge_is_enough(self) -> None:
        files = {**_workflow({"push": {"branches": ["main"]}}), **_workflow("pull_request", name="pr")}
        self.assertEqual(run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS).status, Status.PASS)

    def test_a_command_not_read_runs_when_its_job_does(self) -> None:
        """#917: a pull request's `$CMD`, not read, runs before merge, beside a schedule's `make test`."""
        files = {**_workflow({"schedule": [{"cron": "0 0 * * *"}]}), **_workflow("pull_request", "$CMD", name="pr")}
        self.assertEqual(run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS).status, Status.PASS)
        # After merge, it runs after merge too.
        late = {
            **_workflow({"schedule": [{"cron": "0 0 * * *"}]}),
            **_workflow({"push": {"branches": ["main"]}}, "$CMD", name="push"),
        }
        self.assertEqual(run_in_every_layout(self, ci_present, late, PROJECT_LAYOUTS).status, Status.WARN)

    def test_a_command_not_read_where_ci_runs_late_may_be_a_step(self) -> None:
        """#973: a push-only workflow's one `$CMD`, not read, may build or test: UNKNOWN, as before merge. Allowed, it
        is set aside, and what is left is a placeholder."""
        for on in ({"push": {"branches": ["main"]}}, {"schedule": [{"cron": "0 0 * * *"}]}, "pull_request"):
            with self.subTest(on=on):
                files = _workflow(on, "$CMD")
                self.assertEqual(run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS).status, Status.UNKNOWN)
                options = Options(allow_unknown=True)
                allowed = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS, options=options)
                self.assertEqual(allowed.status, Status.FAIL)
                self.assertIn("a placeholder is no CI", allowed.message)

    def test_a_job_not_read_may_run_before_merge(self) -> None:
        """#917: CI read only after merge, beside a pull request's job another repository's workflow runs, is
        UNKNOWN; WARN when unknowns are allowed."""
        called = {"on": "pull_request", "jobs": {"ci": {"uses": "o/r/.github/workflows/ci.yml@v1"}}}
        files = {**_workflow({"push": {"branches": ["main"]}}), ".github/workflows/pr.yml": json.dumps(called)}
        result = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("whether the CI (GitHub Actions) runs before merge", result.message)
        allowed = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.WARN)

    def test_a_late_result_keeps_what_was_found_and_says_how_to_run_earlier(self) -> None:
        passed = self._run("pull_request")
        for on in ("workflow_dispatch", {"push": {"branches": ["main"]}}):
            with self.subTest(on=on):
                self.assertEqual(self._run(on).details, (*passed.details, "run CI on every pull request or push"))

    def test_a_local_action_s_steps_run_when_the_workflow_does(self) -> None:
        """#917: the steps of `./.github/actions/build` are the calling workflow's job's."""
        action = {"runs": {"using": "composite", "steps": [{"run": "make test", "shell": "bash"}]}}
        steps = [{"uses": "actions/checkout@v4"}, {"uses": "./.github/actions/build"}]
        workflow = {"on": "workflow_dispatch", "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": steps}}}
        files = {
            ".github/workflows/ci.yml": json.dumps(workflow),
            ".github/actions/build/action.yml": json.dumps(action),
        }
        result = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS)
        self.assertEqual((result.status, result.causes), (Status.FAIL, ("by-hand",)))

    def test_defunct_ci_s_steps_do_not_run_before_merge(self) -> None:
        files = {**_workflow("workflow_dispatch"), ".travis.yml": "language: cpp\nscript: make test\n"}
        files["README.md"] = "[![b](https://travis-ci.org/o/r.svg)](https://travis-ci.org/o/r)\n"
        result = run_in_every_layout(self, ci_present, files, PROJECT_LAYOUTS)
        self.assertEqual((result.status, result.causes), (Status.FAIL, ("by-hand",)))

    def test_ci_run_before_merge_anywhere_passes(self) -> None:
        for on in ("pull_request", ["push", "workflow_dispatch"]):
            with self.subTest(on=on):
                self.assertEqual(self._run(on).status, Status.PASS)
