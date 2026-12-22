from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.secret_scanning import secret_scanning
from project_validator.core import Options, Result, Status
from project_validator.policy.secrets import HINT
from tests.support import CI_FILES, FIXTURES, GITHUB_WORKFLOW, github_steps, make_context, temp_project


def _run(files: Mapping[str, str]) -> Result:
    with temp_project(files) as root:
        return secret_scanning.run(make_context(root))


class SecretScanningTests(unittest.TestCase):
    def test_applies_to_every_language(self) -> None:
        self.assertEqual(secret_scanning.languages, frozenset())

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = secret_scanning.run(make_context(FIXTURES / "well_configured_cpp"))
        self.assertEqual(result, Result.passed("secrets are scanned for with gitleaks"))

    def test_fails_without_a_secret_scanner(self) -> None:
        for files in ({}, {GITHUB_WORKFLOW: "jobs: {}\n"}, {"docs/gitleaks.md": "gitleaks"}):
            with self.subTest(files=list(files)):
                self.assertEqual(_run(files), Result.failed("no secret scanning found in what CI runs", HINT))

    def test_passes_with_any_secret_scanner_in_ci(self) -> None:
        scanners = {
            "gitleaks": "uses: gitleaks/gitleaks-action@v2",
            "TruffleHog": "uses: trufflesecurity/trufflehog@main",
            "detect-secrets": "run: detect-secrets-hook --baseline .secrets.baseline",
            "ggshield": "run: ggshield secret scan ci",
            "Nosey Parker": "run: noseyparker scan .",
        }
        for scanner, text in scanners.items():
            with self.subTest(scanner):
                result = _run({**github_steps(text), CI_FILES["GitLab CI"]: ""})
                self.assertEqual(result, Result.passed(f"secrets are scanned for with {scanner}"))

    def test_a_pre_commit_hook_counts_where_pre_commit_ci_runs_it(self) -> None:
        hooks = "repos:\n  - repo: https://github.com/gitleaks/gitleaks\n    hooks:\n      - id: gitleaks\n"
        self.assertEqual(_run({".pre-commit-config.yaml": hooks + "ci:\n  autofix_prs: false\n"}).status, Status.PASS)
        # Without pre-commit.ci the hooks run by hand (#931).
        local = _run({".pre-commit-config.yaml": hooks})
        self.assertEqual((local.status, local.causes), (Status.FAIL, ("by-hand",)))
        self.assertIn("run the local checks in CI (GitHub Actions, GitLab CI, ...) on every change", local.details)
        # With CI that does not run them, the hooks still run only on developers' machines (#809).
        beside = _run({".pre-commit-config.yaml": hooks, **github_steps("run: pytest")})
        said = (
            "gitleaks runs only from .pre-commit-config.yaml on developers' machines, which neither CI nor "
            "pre-commit.ci runs"
        )
        self.assertEqual((beside.status, beside.message, beside.causes), (Status.FAIL, said, ("by-hand",)))

    def test_what_checks_nothing_or_runs_only_sometimes_or_elsewhere_scans_nothing(self) -> None:
        """A help text, a job its rules may not run, and a git hook of another hook manager than pre-commit (only
        pre-commit.ci runs local hooks in CI)."""
        gitlab = {
            ".gitlab-ci.yml": json.dumps({"scan": {"rules": [{"if": "$RUN_SECRETS"}], "script": ["gitleaks detect"]}})
        }
        for files in (
            github_steps("run: gitleaks --help"),
            gitlab,
            {
                "lefthook.yml": "pre-commit:\n  commands:\n    s:\n      run: gitleaks protect\n",
                **github_steps("run: pytest"),
            },
        ):
            with self.subTest(files=list(files)):
                self.assertEqual(_run(files).message, "no secret scanning found in what CI runs")

    def test_fails_when_a_configured_scanner_is_not_run(self) -> None:
        result = _run({".gitleaks.toml": "[allowlist]\n"})
        self.assertEqual(
            result, Result.failed("gitleaks is configured, but neither CI nor a pre-commit hook runs it", HINT)
        )
        result = _run({".secrets.baseline": "{}", ".gitguardian.yml": ""})
        self.assertEqual(
            result.message, "detect-secrets, ggshield are configured, but neither CI nor a pre-commit hook runs them"
        )

    def test_a_scanner_is_claimed_by_its_command_not_its_name(self) -> None:
        for step in ("run: echo gitleaks", "run: ./scripts/no-trufflehog.sh"):
            with self.subTest(step=step):
                self.assertEqual(
                    _run({**github_steps(step), "scripts/no-trufflehog.sh": "echo done\n"}).status, Status.FAIL
                )

    def test_a_scan_that_cannot_fail_ci_is_named_not_counted(self) -> None:
        result = _run(github_steps("run: gitleaks git . || true"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("gitleaks", "\n".join(result.details))

    def test_an_unread_command_makes_it_unknown_unless_allowed(self) -> None:
        files = {**github_steps("run: make scan"), "Makefile": "scan:\n\t$(SCANNER) .\n"}
        with temp_project(files) as root:
            self.assertEqual(secret_scanning.run(make_context(root)).status, Status.UNKNOWN)
            allowed = secret_scanning.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(allowed, Result.failed("no secret scanning found in what CI runs", HINT))
