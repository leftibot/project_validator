"""What CI runs that is read, not unknown: a checkout moved into a folder, and cibuildwheel's test command."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from typing import ClassVar

from project_validator.facts import Command, Unknown, resolved
from tests.support import github_job, make_context, temp_project


def _workflow(*steps: Mapping[str, object]) -> dict[str, str]:
    workflow = {"on": "pull_request", "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": list(steps)}}}
    return {".github/workflows/ci.yml": json.dumps(workflow)}


def _ran(files: dict[str, str]) -> tuple[list[tuple[str, ...]], list[str]]:
    with temp_project(files) as root:
        facts = make_context(root).facts
    return [resolved(command) for command in facts.of(Command)], [fact.subject for fact in facts.of(Unknown)]


class MovedCheckoutTests(unittest.TestCase):
    def test_paths_under_the_checkout_folder_are_the_repositorys(self) -> None:
        checkout = {"uses": "actions/checkout@v4", "with": {"path": "source"}}
        action = {"runs": {"using": "composite", "steps": [{"run": "ctest", "shell": "bash"}]}}
        files = {
            "ci/build.sh": "#!/bin/sh\ncmake --build build\n",
            ".github/actions/run/action.yml": json.dumps(action),
            **_workflow(checkout, {"run": "source/ci/build.sh"}, {"uses": "./source/.github/actions/run"}),
        }
        ran, unknown = _ran(files)
        self.assertIn(("cmake", "--build", "build"), ran)
        self.assertIn(("ctest",), ran)
        self.assertEqual(unknown, [])

    def test_a_step_in_the_checkout_folder_runs_at_the_root(self) -> None:
        checkout = {"uses": "actions/checkout@v4", "with": {"path": "source"}}
        with temp_project(_workflow(checkout, {"run": "make -C ci", "working-directory": "source"})) as root:
            [make] = [command for command in make_context(root).facts.of(Command) if command.argv[0] == "make"]
        self.assertEqual((make.argv, make.directory), (("make", "-C", "ci"), None))

    def test_another_repositorys_checkout_moves_nothing(self) -> None:
        checkout = {"uses": "actions/checkout@v4", "with": {"repository": "o/tools", "path": "tools"}}
        _, unknown = _ran(_workflow(checkout, {"run": "tools/run.sh"}))
        self.assertEqual(unknown, ["the script tools/run.sh"])


class CibuildwheelTests(unittest.TestCase):
    def test_the_test_command_from_the_step_environment_runs(self) -> None:
        step = {"uses": "pypa/cibuildwheel@v3", "env": {"CIBW_TEST_COMMAND": "pytest {project}/tests"}}
        ran, unknown = _ran(_workflow(step))
        self.assertIn(("pytest", "./tests"), ran)
        self.assertEqual(unknown, [])

    def test_the_test_command_from_the_configuration_file_runs(self) -> None:
        config = '[tool.cibuildwheel]\ntest-command = "python -m pytest {package}"\n'
        step = {"uses": "pypa/cibuildwheel@v3", "with": {"config-file": "cibw.toml"}}
        ran, _ = _ran({"cibw.toml": config, **_workflow(step)})
        self.assertIn(("python", "-m", "pytest", "."), ran)

    def test_a_listed_test_command_runs_each_line_and_a_broken_file_is_unknown(self) -> None:
        step = _workflow({"uses": "pypa/cibuildwheel@v3"})
        ran, _ = _ran({"pyproject.toml": '[tool.cibuildwheel]\ntest-command = ["pytest a", "pytest b"]\n', **step})
        self.assertTrue({("pytest", "a"), ("pytest", "b")} <= set(ran))
        ran, unknown = _ran({"pyproject.toml": "[tool.cibuildwheel\n", **step})
        self.assertEqual(ran, [("cibuildwheel",)])
        self.assertIn("the cibuildwheel test command in pyproject.toml", unknown)

    def test_without_a_test_command_it_tests_nothing(self) -> None:
        ran, unknown = _ran(_workflow({"uses": "pypa/cibuildwheel@v3"}))
        self.assertEqual(ran, [("cibuildwheel",)])
        self.assertEqual(unknown, [])


if __name__ == "__main__":
    unittest.main()


class ComposedRunTests(unittest.TestCase):
    """libgit2: a checkout to `source`, its own composite action with an input expression as its shell, a job env from
    the matrix, and `cd ${BUILD_WORKSPACE:-.}/build && ../source/ci/test.sh` (a folder CI makes)."""

    _ACTION: ClassVar[dict[str, object]] = {
        "inputs": {"command": {"required": True}, "shell": {"default": "bash"}},
        "runs": {
            "using": "composite",
            "steps": [{"run": "${{ inputs.command }}", "shell": "${{ inputs.shell != '' && inputs.shell || 'bash' }}"}],
        },
    }
    _WORKFLOW: ClassVar[dict[str, object]] = {
        "on": "pull_request",
        "jobs": {
            "build": {
                "runs-on": "ubuntu-latest",
                "strategy": {"matrix": {"platform": [{"env": {"CFLAGS": "-fsanitize=address"}, "shell": "bash"}]}},
                "env": "${{ matrix.platform.env }}",
                "steps": [
                    {"uses": "actions/checkout@v4", "with": {"path": "source"}},
                    {
                        "uses": "./source/.github/actions/run-build",
                        "with": {
                            "command": "cd ${BUILD_WORKSPACE:-.}/build && ../source/ci/test.sh",
                            "shell": "${{ matrix.platform.shell }}",
                        },
                    },
                ],
            }
        },
    }

    def test_the_script_runs_and_the_matrix_env_is_the_job_s(self) -> None:
        files = {
            ".github/workflows/ci.yml": json.dumps(self._WORKFLOW),
            ".github/actions/run-build/action.yml": json.dumps(self._ACTION),
            "ci/test.sh": "#!/bin/sh\nset -e\nctest --output-on-failure\n",
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
            ran = [command for command in facts.of(Command) if resolved(command)[:1] == ("ctest",)]
            self.assertTrue(ran)
            self.assertEqual(ran[0].env.get("CFLAGS"), "-fsanitize=address")
            self.assertEqual([u for u in facts.of(Unknown) if "test.sh" in u.subject], [])


class RunsNoCheckTests(unittest.TestCase):
    """libgit2: commands that cannot run a check are not unknowns, whatever their program."""

    def _unknowns(self, files: dict[str, str]) -> list[str]:
        with temp_project(files) as root:
            return [unknown.subject for unknown in make_context(root).facts.of(Unknown)]

    def test_an_unknown_program_asked_its_version_and_an_eval_of_one_assignment(self) -> None:
        script = '#!/bin/sh\nset -e\n"${CC}" --version\neval "skip=\\${SKIP_${1}}"\n'
        files = {"ci/build.sh": script, **github_job("ubuntu-latest", "ci/build.sh")}
        self.assertEqual(self._unknowns(files), [])

    def test_what_a_scheduled_workflow_s_script_runs_hides_nothing(self) -> None:
        workflow = {
            "on": {"schedule": [{"cron": "0 4 * * *"}]},
            "jobs": {"bench": {"runs-on": "ubuntu-latest", "steps": [{"run": "ci/bench.sh"}]}},
        }
        files = {".github/workflows/bench.yml": json.dumps(workflow), "ci/bench.sh": '#!/bin/sh\n"$1" run\n'}
        self.assertEqual(self._unknowns(files), [])


class BaseBranchWorkflowsTests(unittest.TestCase):
    """cli's triage: another repository's workflow run before merge only on pull_request_target runs the base
    branch's code, so what it runs hides nothing; on pull_request it is a black box."""

    def _unknowns(self, on: object, uses: str = "org/shared/.github/workflows/triage.yml@v1") -> list[str]:
        workflow = {"on": on, "jobs": {"triage": {"uses": uses}}}
        with temp_project({".github/workflows/triage.yml": json.dumps(workflow)}) as root:
            return [unknown.subject for unknown in make_context(root).facts.of(Unknown) if unknown.hides == "jobs"]

    def test_pull_request_target_only_hides_nothing(self) -> None:
        self.assertEqual(self._unknowns({"pull_request_target": {}, "schedule": [{"cron": "0 4 * * *"}]}), [])
        self.assertNotEqual(self._unknowns({"pull_request": {}}), [])

    def test_a_workflow_of_this_repository_not_read_still_hides_its_jobs(self) -> None:
        """Only another repository's workflow runs the base branch's code there (#973)."""
        self.assertEqual(self._unknowns({"pull_request_target": {}}, "./.github/workflows/gone.yml"), ["job triage"])
