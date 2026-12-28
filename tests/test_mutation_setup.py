"""The repository's mutation testing: mutmut's copy holds every package the tests import; the workflow fails with it."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "mutation-testing.yml"
FULL_RUN = ROOT / ".github" / "workflows" / "mutation-full.yml"
# Seconds: the slowest test takes about 90 on a developer machine.
TEST_TIMEOUT = 600


def _pull_request_script() -> str:
    """The mutmut job's step that mutates a pull request's changed functions."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return str(
        next(step["run"] for step in workflow["jobs"]["mutmut"]["steps"] if "budget_minutes" in step.get("run", ""))
    )


def _imported_top_level_names() -> set[str]:
    names: set[str] = set()
    for path in (ROOT / "tests").rglob("*.py"):
        if "fixtures" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.split(".")[0])
    return names


class MutationSetupTests(unittest.TestCase):
    def test_every_repository_package_the_tests_import_is_copied_for_mutmut(self) -> None:
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
        copied = {Path(path).parts[0] for path in (*config["source_paths"], *config["also_copy"])}
        copied.add("tests")  # mutmut copies the tests directory itself
        packages = {name for name in _imported_top_level_names() if (ROOT / name / "__init__.py").is_file()}
        self.assertEqual(packages - copied, set())

    def test_steps_that_pipe_mutmut_fail_when_mutmut_fails(self) -> None:
        # Without an explicit shell, GitHub runs "bash -e {0}" without pipefail, so "mutmut run | tee run.log" would
        # pass whatever mutmut returned. "shell: bash" adds pipefail.
        for workflow in (yaml.safe_load(path.read_text(encoding="utf-8")) for path in (WORKFLOW, FULL_RUN)):
            self._pipes_fail(workflow)

    def _pipes_fail(self, workflow: dict[str, Any]) -> None:
        default = workflow.get("defaults", {}).get("run", {}).get("shell")
        for job in workflow["jobs"].values():
            job_default = job.get("defaults", {}).get("run", {}).get("shell", default)
            for step in job["steps"]:
                script = step.get("run", "")
                if any("mutmut" in line and "|" in line for line in script.splitlines()):
                    self.assertEqual(step.get("shell", job_default), "bash", step.get("name"))

    def test_the_mutation_step_caps_each_worker_s_memory(self) -> None:
        # A mutant that appends in an endless loop outgrows mutmut's CPU-time limit; a memory cap kills it instead
        # of exhausting the runner.
        workflows = [yaml.safe_load(path.read_text(encoding="utf-8")) for path in (WORKFLOW, FULL_RUN)]
        scripts = [
            step.get("run", "") for workflow in workflows for job in workflow["jobs"].values() for step in job["steps"]
        ]
        running = [script for script in scripts if "mutmut run" in script]
        self.assertTrue(running)
        for script in running:
            self.assertRegex(script, r"\bulimit -[vd] \d+")

    @unittest.skipIf(
        sys.platform == "win32",
        "the mutation workflow runs on Linux; the bash Windows finds first is the WSL launcher, with no Linux",
    )
    def test_running_out_of_budget_is_reported_not_failed(self) -> None:
        # timeout sends INT at the budget's end and KILL two minutes later. mutmut may ignore INT in its stats pass,
        # so 137 means the budget ran out, like 124.
        script = _pull_request_script()
        check = next(line.strip() for line in script.splitlines() if line.strip().startswith('[ "$status" -eq 0 ]'))
        for status, code in (("0", 0), ("124", 0), ("137", 0), ("1", 1)):
            with self.subTest(status=status):
                ran = subprocess.run(  # noqa: S603 - bash with the workflow's own line
                    ["bash", "-c", f"status={status}; {check}"],  # noqa: S607 - bash from PATH
                    check=False,
                )
                self.assertEqual(min(ran.returncode, 1), code)

    @unittest.skipIf(
        sys.platform == "win32",
        "the mutation workflow runs on Linux; the bash Windows finds first is the WSL launcher, with no Linux",
    )
    def test_a_run_that_checked_no_mutant_fails(self) -> None:
        # #633: the budget ran out in the stats pass, no mutant was checked, and the job passed.
        script = _pull_request_script()
        check = next(line.strip() for line in script.splitlines() if line.strip().startswith('[ "$checked" -gt 0 ]'))
        for checked, code in (("0", 1), ("3", 0)):
            with self.subTest(checked=checked):
                ran = subprocess.run(  # noqa: S603 - bash with the workflow's own line
                    ["bash", "-c", f"checked={checked}; budget_minutes=75; {check}"],  # noqa: S607 - bash from PATH
                    check=False,
                    capture_output=True,
                )
                self.assertEqual(ran.returncode, code)

    def test_the_budget_and_its_kill_fit_in_the_job_s_timeout(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        job = workflow["jobs"]["mutmut"]
        script = next(step["run"] for step in job["steps"] if "budget_minutes" in step.get("run", ""))
        # The workflow sets budget_minutes.
        budget = int(re.search(r"budget_minutes=(\d+)", script)[1])  # type: ignore[index]
        # Priming run (5 minutes), the budget, timeout's 2 minutes before KILL, setup and the report.
        self.assertLessEqual(5 + budget + 2 + 5, job["timeout-minutes"])
        self.assertGreaterEqual(budget, 30)

    def test_the_fresh_import_test_is_left_out_of_mutation_runs(self) -> None:
        # It imports every module afresh, so mutmut maps every import-time function to it, yet it only kills mutants
        # that break an import; the rest each cost 70 seconds and survived.
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
        arguments = config["pytest_add_cli_args"]
        test = "tests/test_architecture.py::ArchitectureTests::test_every_module_imports_on_its_own"
        self.assertIn(test, [arguments[index + 1] for index, word in enumerate(arguments[:-1]) if word == "--deselect"])

    def test_verdicts_are_restored_before_mutmut_tests_and_saved_after_it(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        steps = workflow["jobs"]["mutmut"]["steps"]
        uses = [step.get("uses", "").split("@")[0] for step in steps]
        restore, save = uses.index("actions/cache/restore"), uses.index("actions/cache/save")
        mutating = [index for index, step in enumerate(steps) if "mutmut " in step.get("run", "")]
        saving = next(index for index, step in enumerate(steps) if "mutation_cache.py save" in step.get("run", ""))
        self.assertTrue(mutating)
        self.assertLess(restore, min(mutating))
        self.assertLess(max(mutating), saving)
        self.assertLess(saving, save)
        key = "mutmut-${{ github.run_id }}-${{ github.run_attempt }}"
        self.assertEqual(steps[restore]["with"]["key"], key)
        self.assertEqual(steps[restore]["with"]["restore-keys"], "mutmut-")
        self.assertEqual(steps[save]["with"]["key"], key)
        # A run stopped by its budget still keeps the verdicts it reached.
        self.assertIn("always()", steps[saving]["if"])
        self.assertIn("always()", steps[save]["if"])
        # Kept with the pull request's head: the merge commit checked out is gone from the next push's history.
        self.assertEqual(steps[saving]["env"]["COMMIT"], "${{ github.event.pull_request.head.sha || github.sha }}")
        self.assertIn('"$COMMIT"', steps[saving]["run"])

    def test_the_cached_verdicts_are_merged_after_the_copy_is_made_and_before_the_mutants_run(self) -> None:
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        for step in workflow["jobs"]["mutmut"]["steps"]:
            lines = [line.strip() for line in step.get("run", "").splitlines()]
            if not any("mutation_cache.py restore" in line for line in lines):
                continue
            with self.subTest(step["name"]):
                restoring = next(index for index, line in enumerate(lines) if "mutation_cache.py restore" in line)
                copied = lines.index("git -C mutants add -A")
                testing = [index for index, line in enumerate(lines) if "mutmut run" in line or "mutmut print" in line]
                self.assertLess(copied, restoring)
                self.assertLess(restoring, max(testing))

    def test_a_push_to_main_collects_the_stats_a_new_pull_request_starts_from(self) -> None:
        # A pull request reads only its own branch's and its base branch's caches.
        # CI calls this workflow, so it sees CI's event: a push to main.
        ci = yaml.safe_load((WORKFLOW.parent / "ci.yml").read_text(encoding="utf-8"))
        self.assertEqual(ci[True]["push"], {"branches": ["main"]})
        self.assertEqual(ci["jobs"]["mutation-testing"]["uses"], "./.github/workflows/mutation-testing.yml")
        workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn("workflow_call", workflow[True])
        stats = [
            step for step in workflow["jobs"]["mutmut"]["steps"] if "mutmut print-time-estimates" in step.get("run", "")
        ]
        self.assertEqual([step["if"] for step in stats], ["github.event_name == 'push'"])
        # Always cold: `print-time-estimates` on cached stats drops the test-to-function map (mutmut prunes functions
        # whose mutants that process did not generate), so the next run would test mutants against almost nothing.
        self.assertNotIn("mutation_cache.py restore", stats[0]["run"])

    def test_the_summary_lists_only_the_survivors_of_the_changed_functions(self) -> None:
        script = _pull_request_script()
        self.assertIn("mutation_cache.py survivors patterns.txt", script)

    def test_a_change_to_the_requirements_tests_every_mutant_again(self) -> None:
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
        self.assertEqual(config["on_dependency_change"], "rerun")
        # Keying on all tracked files would reset everything whenever a fixture or snapshot changes.
        self.assertFalse(config["use_git_change_detection"])
        self.assertIn(".github/requirements/mutation.txt", config["cache_invalidation_files"])

    def test_a_test_that_never_ends_fails_alone_instead_of_hanging_the_run(self) -> None:
        # pytest-timeout goes on the command line: in the pytest settings it would warn (an error under -W error)
        # where the plugin is not installed.
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
        self.assertIn(f"--timeout={TEST_TIMEOUT}", config["pytest_add_cli_args"])
        requirements = (ROOT / ".github" / "requirements" / "mutation.in").read_text(encoding="utf-8")
        self.assertRegex(requirements, r"(?m)^pytest-timeout==")
        ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
        test = next(step["run"] for step in ci["jobs"]["test"]["steps"] if step.get("name") == "Test")
        self.assertIn(f"--timeout={TEST_TIMEOUT}", test)
        self.assertRegex(
            (ROOT / ".github" / "requirements" / "test.in").read_text(encoding="utf-8"), r"(?m)^pytest-timeout=="
        )
        self.assertIn("timeout-minutes", ci["jobs"]["test"])


class FullRunTests(unittest.TestCase):
    """The weekly full mutation run: shards of the package, each continuing from its own cache."""

    def setUp(self) -> None:
        self.workflow = yaml.safe_load(FULL_RUN.read_text(encoding="utf-8"))
        self.job = self.workflow["jobs"]["mutmut"]
        self.script = next(step["run"] for step in self.job["steps"] if "mutmut run" in step.get("run", ""))

    def test_it_runs_weekly_and_on_demand(self) -> None:
        self.assertEqual(set(self.workflow[True]), {"schedule", "workflow_dispatch"})

    def test_every_shard_runs_and_names_the_shard_count(self) -> None:
        shards = self.job["strategy"]["matrix"]["shard"]
        self.assertEqual(shards, list(range(1, len(shards) + 1)))
        self.assertIn(f'--shard "${{{{ matrix.shard }}}}/{len(shards)}"', self.script)

    def test_each_shard_continues_from_its_own_cache(self) -> None:
        steps = self.job["steps"]
        uses = [step.get("uses", "").split("@")[0] for step in steps]
        restored = steps[uses.index("actions/cache/restore")]["with"]
        saved = steps[uses.index("actions/cache/save")]
        self.assertEqual(restored["restore-keys"], "mutmut-full-${{ matrix.shard }}-")
        self.assertEqual(
            restored["key"], "mutmut-full-${{ matrix.shard }}-${{ github.run_id }}-${{ github.run_attempt }}"
        )
        self.assertEqual(saved["with"]["key"], restored["key"])
        self.assertIn("always()", saved["if"])

    def test_the_verdicts_are_kept_with_the_commit_they_were_made_at(self) -> None:
        """`mutation_cache.py save` needs that commit (upstream #970): without it every shard failed after its run."""
        [saving] = [step for step in self.job["steps"] if "mutation_cache.py save" in step.get("run", "")]
        self.assertEqual(saving["env"]["COMMIT"], "${{ github.sha }}")
        self.assertIn('"$COMMIT"', saving["run"])

    def test_the_cached_verdicts_are_merged_after_the_copy_is_made(self) -> None:
        lines = [line.strip() for line in self.script.splitlines()]
        restoring = next(index for index, line in enumerate(lines) if "mutation_cache.py restore" in line)
        self.assertLess(lines.index("git -C mutants add -A"), restoring)
        self.assertLess(
            restoring,
            max(index for index, line in enumerate(lines) if line.startswith("timeout") and "mutmut run" in line),
        )

    def test_the_budget_and_its_kill_fit_in_the_job_s_timeout(self) -> None:
        # The workflow sets budget_minutes.
        budget = int(re.search(r"budget_minutes=(\d+)", self.script)[1])  # type: ignore[index]
        self.assertLessEqual(5 + budget + 2 + 10, self.job["timeout-minutes"])
        self.assertLessEqual(self.job["timeout-minutes"], 360)

    def test_the_summary_names_the_survivors_that_are_new_since_the_last_run(self) -> None:
        self.assertIn("comm -13", self.script)


if __name__ == "__main__":
    unittest.main()
