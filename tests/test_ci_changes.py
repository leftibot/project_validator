"""Change detection in CI (upstream #542): a pull request skips only the heavy jobs whose files it leaves alone."""

from __future__ import annotations

import contextlib
import io
import os
import unittest
from pathlib import Path
from unittest import mock

import yaml

from tests import ci_changes
from tests.support import commit_all, git_at, temp_project

ROOT = Path(__file__).resolve().parent.parent
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
Needs = dict[str, dict[str, object]]
RUN_ALL = {"skip_code": False, "skip_browsers": False}


class SkippableTests(unittest.TestCase):
    def test_prose_alone_skips_every_heavy_job(self) -> None:
        changed = ["changelog.d/x.md", "CHANGELOG.md", ".github/ISSUE_TEMPLATE/bug.yml"]
        self.assertEqual(ci_changes.skippable(changed), {"skip_code": True, "skip_browsers": True})

    def test_the_sites_sources_still_run_the_browsers(self) -> None:
        for path in ("docs/checks.md", "README.md", "project_reports/README.md"):
            with self.subTest(path=path):
                self.assertEqual(ci_changes.skippable([path]), {"skip_code": True, "skip_browsers": False})

    def test_any_other_file_runs_everything(self) -> None:
        for path in ("emptyproof/core.py", "pyproject.toml", "docs.py", "changelog.dx", "web/index.html"):
            with self.subTest(path=path):
                self.assertEqual(ci_changes.skippable(["docs/usage.md", path]), RUN_ALL)

    def test_an_empty_diff_runs_everything(self) -> None:
        self.assertEqual(ci_changes.skippable([]), RUN_ALL)


class SkippableCommandTests(unittest.TestCase):
    def test_the_outputs_come_from_the_branchs_diff_with_its_base(self) -> None:
        with temp_project({"emptyproof/core.py": "A = 1\n"}) as root:
            git_at(root, "init", "-q", "-b", "main")
            commit_all(root)
            (root / "docs").mkdir()
            (root / "docs" / "usage.md").write_text("# Usage\n", encoding="utf-8")
            commit_all(root)
            self.assertEqual(_main(root, "skippable", "main~1"), (0, "skip_code=true\nskip_browsers=false\n", ""))

    def test_a_diff_that_cannot_be_computed_fails_and_prints_no_output(self) -> None:
        with temp_project({}) as root:
            git_at(root, "init", "-q")
            code, out, error = _main(root, "skippable", "origin/main")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("cannot compare this branch with origin/main", error)


def _main(root: Path, *arguments: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(ci_changes, "ROOT", root),
        contextlib.redirect_stdout(stdout),
        contextlib.redirect_stderr(stderr),
    ):
        code = ci_changes.main(list(arguments))
    return code, stdout.getvalue(), stderr.getvalue()


def _needs(skips: dict[str, str], *, detection: str = "success", **results: str) -> Needs:
    """GitHub's `needs` context: the change detection with its outputs, then each job's result."""
    needs: Needs = {"changes": {"result": detection, "outputs": skips}}
    return needs | {job: {"result": result} for job, result in results.items()}


class VerdictTests(unittest.TestCase):
    def test_passed_jobs_pass(self) -> None:
        self.assertEqual(ci_changes.failed(_needs({}, lint="success", **{"reference-projects": "success"})), [])

    def test_a_job_skipped_by_its_output_passes(self) -> None:
        skips = {"skip_code": "true", "skip_browsers": "false"}
        needs = _needs(skips, fuzzing="skipped", **{"reference-projects": "skipped"})
        self.assertEqual(ci_changes.failed(needs), [])

    def test_a_job_skipped_without_its_output_fails(self) -> None:
        needs = _needs({"skip_code": "true", "skip_browsers": "false"}, browsers="skipped", lint="skipped")
        self.assertEqual(ci_changes.failed(needs), ["browsers: skipped", "lint: skipped"])

    def test_a_failed_or_cancelled_job_fails(self) -> None:
        needs = _needs({"skip_code": "true"}, test="cancelled", **{"reference-projects": "failure"})
        self.assertEqual(ci_changes.failed(needs), ["test: cancelled", "reference-projects: failure"])

    def test_a_failed_detection_fails_and_skips_nothing(self) -> None:
        needs = _needs({}, detection="failure", **{"reference-projects": "skipped"})
        self.assertEqual(ci_changes.failed(needs), ["changes: failure", "reference-projects: skipped"])

    def test_the_command_reads_the_needs_context(self) -> None:
        for needs, expected in (('{"lint": {"result": "success"}}', 0), ('{"lint": {"result": "failure"}}', 1)):
            with self.subTest(needs=needs), mock.patch.dict(os.environ, {"NEEDS": needs}):
                self.assertEqual(_main(ROOT, "verdict")[0], expected)


class WorkflowTests(unittest.TestCase):
    """ci.yml as the scripts expect it."""

    def test_each_gated_job_runs_unless_its_output_is_true(self) -> None:
        for job, output in ci_changes.GATED.items():
            with self.subTest(job=job):
                self.assertEqual(CI["jobs"][job]["needs"], "changes")
                self.assertEqual(
                    CI["jobs"][job]["if"], f"${{{{ !cancelled() && needs.changes.outputs.{output} != 'true' }}}}"
                )

    def test_the_detection_gives_every_output(self) -> None:
        self.assertEqual(set(CI["jobs"]["changes"]["outputs"]), set(ci_changes.SKIPPABLE))

    def test_the_required_job_needs_every_other_job_and_always_runs(self) -> None:
        required = CI["jobs"]["required"]
        self.assertEqual(set(required["needs"]), set(CI["jobs"]) - {"required"})
        self.assertEqual(required["if"], "always()")

    def test_only_the_gated_jobs_have_a_condition(self) -> None:
        conditional = {job for job, found in CI["jobs"].items() if "if" in found}
        self.assertEqual(conditional, {*ci_changes.GATED, "required"})


if __name__ == "__main__":
    unittest.main()
