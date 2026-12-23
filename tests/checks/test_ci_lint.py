from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.checks.ci_lint import ci_lint
from project_validator.core import Options, Result, Status
from tests.support import CI_FILES, FIXTURES, GITHUB_WORKFLOW, github_steps, make_context, temp_project

GITHUB_HINT = "GitHub Actions: run actionlint (rhysd/actionlint) or zizmor (zizmorcore/zizmor-action) in CI"


def _run(files: Mapping[str, str]) -> Result:
    with temp_project(files) as root:
        return ci_lint.run(make_context(root))


class CiLintTests(unittest.TestCase):
    def test_applies_to_every_language(self) -> None:
        self.assertEqual(ci_lint.languages, frozenset())

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = ci_lint.run(make_context(FIXTURES / "well_configured_cpp"))
        self.assertEqual(result, Result.passed("CI lints its configuration (GitHub Actions: actionlint, zizmor)"))

    def test_is_skipped_without_ci(self) -> None:
        self.assertEqual(_run({}), Result(status=Status.SKIP, message="no CI configuration"))

    def test_is_skipped_when_no_linter_is_known_for_the_providers(self) -> None:
        result = _run({CI_FILES["Jenkins"]: "actionlint", CI_FILES["Drone"]: ""})
        self.assertEqual(
            result, Result(status=Status.SKIP, message="no configuration linter is known for Jenkins, Drone")
        )

    def test_each_provider_has_its_linters(self) -> None:
        cases = {
            "GitHub Actions": (github_steps("uses: rhysd/actionlint@v1")[GITHUB_WORKFLOW], "actionlint"),
            "GitLab CI": ("lint:\n  script: glab ci lint\n", "glab ci lint"),
            "CircleCI": (
                "jobs:\n  lint:\n    docker: [{image: cimg/base:current}]\n"
                "    steps:\n      - run: circleci config validate\n",
                "circleci config validate",
            ),
        }
        for provider, (text, linter) in cases.items():
            with self.subTest(provider):
                result = _run({CI_FILES[provider]: text})
                self.assertEqual(result, Result.passed(f"CI lints its configuration ({provider}: {linter})"))

    def test_gitlab_configuration_can_be_linted_by_other_means(self) -> None:
        for text in ("gitlab-ci-local --preview > /dev/null", "curl $CI_API/api/v4/projects/42/ci/lint"):
            with self.subTest(text=text):
                self.assertEqual(_run({".gitlab-ci.yml": f"lint:\n  script: {text}\n"}).status, Status.PASS)

    def test_a_pre_commit_hook_counts(self) -> None:
        hooks = "repos:\n  - repo: https://github.com/woodruffw/zizmor-pre-commit\n    hooks:\n      - id: zizmor\n"
        result = _run({**github_steps("run: pre-commit run --all-files"), ".pre-commit-config.yaml": hooks})
        self.assertEqual(result, Result.passed("CI lints its configuration (GitHub Actions: zizmor)"))
        # Where CI does not run it, it runs only on developers' machines (#809).
        result = _run({GITHUB_WORKFLOW: "jobs: {}\n", ".pre-commit-config.yaml": hooks})
        self.assertEqual(result.status, Status.FAIL)

    def test_fails_naming_each_provider_left_unlinted(self) -> None:
        self.assertEqual(
            _run({GITHUB_WORKFLOW: "jobs: {}\n"}),
            Result.failed("CI does not lint its GitHub Actions configuration", GITHUB_HINT),
        )
        result = _run({**github_steps("run: actionlint"), ".gitlab-ci.yml": "", CI_FILES["Jenkins"]: ""})
        self.assertEqual(
            result,
            Result.failed(
                "CI does not lint its GitLab CI configuration",
                "GitLab CI: run glab ci lint (or gitlab-ci-local --preview) in CI",
            ),
        )

    def test_a_linter_is_claimed_by_its_command_not_its_name(self) -> None:
        for step in ("run: echo actionlint", "run: zizmor-report --help", "run: gitlab-ci-local lint"):
            with self.subTest(step=step):
                self.assertEqual(_run(github_steps(step)).status, Status.FAIL)

    def test_a_lint_that_cannot_fail_ci_is_named_not_counted(self) -> None:
        result = _run(github_steps("run: actionlint || true"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("actionlint", "\n".join(result.details))


class CiLintUnknownTests(unittest.TestCase):
    def test_an_unknown_answer_is_an_error_unless_allowed(self) -> None:
        files = {
            GITHUB_WORKFLOW: "jobs:\n  l:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make lint\n",
            "Makefile": "lint:\n\t$(LINTER) .\n",
        }
        with temp_project(files) as root:
            self.assertEqual(ci_lint.run(make_context(root)).status, Status.UNKNOWN)
            allowed = ci_lint.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(allowed, Result.failed("CI does not lint its GitHub Actions configuration", GITHUB_HINT))
