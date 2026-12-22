"""mise: the tasks `mise run <task>` runs, dependencies first (upstream #486)."""

from __future__ import annotations

import unittest

from project_validator.build_systems.mise import _body, _task
from project_validator.build_systems.mise import _run as run_task
from project_validator.facts import Origin
from project_validator.facts.expansion import Script
from tests.support import run_through

# CPM.cmake's mise.toml, shortened, plus other task forms: a command list, a directory, a file task.
MISE = """\
[tools]
cmake = "3.30"

[tasks]
"init:cmake" = { description = "Configure CMake", run = "cmake -Stest -Bbuild/test" }
"test" = { run = "mise run test:unit && mise run lint" }

[tasks."check:format"]
depends = ["init:cmake"]
run = "cmake --build build/test --target check-format"

[tasks."test:unit"]
depends = "init:cmake"
run = ["ctest --test-dir build/test", "ruby test/runner.rb"]

[tasks.docs]
dir = "docs"
run = "mkdocs build --strict"
"""


def _run(line: str, files: dict[str, str] | None = None) -> tuple[list[tuple[str, ...]], list[str]]:
    """What `line` runs through mise (argv, and directory where it moves), and the unknowns' subjects."""
    commands, unknowns = run_through({"mise.toml": MISE, **(files or {})}, line)
    return [argv for argv in commands if argv[0] != "mise"], unknowns


class MiseTests(unittest.TestCase):
    def test_a_task_runs_its_dependencies_then_its_commands(self) -> None:
        self.assertEqual(
            _run("mise run check:format"),
            ([("cmake", "-Stest", "-Bbuild/test"), ("cmake", "--build", "build/test", "--target", "check-format")], []),
        )
        self.assertEqual(
            _run("mise r test:unit"),
            (
                [
                    ("cmake", "-Stest", "-Bbuild/test"),
                    ("ctest", "--test-dir", "build/test"),
                    ("ruby", "test/runner.rb"),
                ],
                [],
            ),
        )
        self.assertEqual(_run("mise run docs"), ([("mkdocs", "build", "--strict", "@docs")], []))

    def test_a_file_task_is_the_projects_script(self) -> None:
        files = {"mise-tasks/lint": "#!/bin/sh\nshellcheck *.sh\n", ".mise/tasks/fmt/check": "#!/bin/sh\nshfmt -d .\n"}
        self.assertEqual(_run("mise run lint", files)[0], [("mise-tasks/lint",), ("shellcheck", "*.sh")])
        self.assertEqual(_run("mise run fmt:check", files)[0], [(".mise/tasks/fmt/check",), ("shfmt", "-d", ".")])

    def test_a_configuration_that_does_not_parse_is_unknown(self) -> None:
        # It may define the task, so a file task of that name is not taken in its place.
        files = {"mise.toml": "[tasks\n", "mise-tasks/lint": "#!/bin/sh\nshellcheck *.sh\n"}
        self.assertEqual(_run("mise run lint", files), ([], ["the mise task lint"]))

    def test_a_task_no_configuration_defines_is_unknown(self) -> None:
        self.assertEqual(_run("mise run test")[1], ["the mise task lint"])
        self.assertEqual(_run("mise run nope")[1], ["the mise task nope"])
        self.assertEqual(_run("mise run nope", {"mise.toml": "[tasks\n"})[1], ["the mise task nope"])
        # Other subcommands run no task.
        self.assertEqual(_run("mise install"), ([], []))


class TaskBodyTests(unittest.TestCase):
    """A task's commands, the arguments given appended, where it runs."""

    def test_each_command_runs_in_the_task_s_directory_or_the_configuration_s(self) -> None:
        origin = Origin(path="tools/mise.toml", at=("tasks", "t"))
        self.assertEqual(
            list(_body({"run": ["a", "b"], "dir": "sub"}, "tools/mise.toml", "t", ["x y"])),
            [
                Script(text="a 'x y'", origin=origin, directory="tools/sub"),
                Script(text="b 'x y'", origin=origin, directory="tools/sub"),
            ],
        )
        tools = list(_body({"run": "a"}, "tools/mise.toml", "t", []))
        self.assertEqual(tools, [Script(text="a", origin=origin, directory="tools")])
        root = Origin(path="mise.toml", at=("tasks", "t"))
        self.assertEqual(
            list(_body({"run": "a"}, "mise.toml", "t", [])), [Script(text="a", origin=root, directory=".")]
        )

    def test_a_bare_command_is_the_task_s_run(self) -> None:
        tasks = {"a": "echo a", "b": {"run": "echo b", "depends": "a"}}
        self.assertEqual((_task(tasks, "a"), _task(tasks, "b")), ({"run": "echo a"}, tasks["b"]))
        found = [(script.text, script.origin.at) for script in run_task(tasks, "mise.toml", "b", [])]
        self.assertEqual(found, [("echo a", ("tasks", "a")), ("echo b", ("tasks", "b"))])


if __name__ == "__main__":
    unittest.main()
