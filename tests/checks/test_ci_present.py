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
        configured = self._run({".pre-commit-config.yaml": "ci:\n  autofix_prs: false\nrepos: []\n"})
        self.assertEqual(configured.message, "CI configuration found for pre-commit.ci")
        # Without a ci: section the hooks run locally, by hand (#931).
        for text in ("repos: []\n", "ci: ["):
            with self.subTest(text=text):
                local = self._run({".pre-commit-config.yaml": text})
                self.assertEqual((local.status, local.causes), (Status.FAIL, ("by-hand",)))
                self.assertIn("pre-commit run --all-files", local.message)

    def test_passes_with_every_ci_provider(self) -> None:
        for provider, path in CI_FILES.items():
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "make test"))
                self.assertEqual(result.status, Status.PASS)
                self.assertEqual(result.message, f"CI configuration found for {provider}")
                self.assertEqual(result.details, (path,))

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
