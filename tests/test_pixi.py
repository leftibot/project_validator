"""pixi: the tasks `pixi run <task>` runs, dependencies first, or the program it runs in the environment (#208)."""

from __future__ import annotations

import unittest

from project_validator.build_systems.pixi import _body, _manifest, _pixi_run
from project_validator.facts import Command, Origin, Unknown
from project_validator.facts.expansion import Script
from tests.support import github_job, make_context, run_through, temp_project

# typst-fletcher's pixi.toml, with the other forms a task takes: a table with dependencies and a directory, a list,
# arguments with defaults, a feature's and a platform's tasks.
PIXI = """\
[project]
name = "fletcher"
channels = ["conda-forge"]

[tasks]
compile = "scripts/compile.nu"
test = "tt run"
check = { cmd = "typos", depends-on = ["compile"] }
docs = { cmd = "typst compile manual.typ", cwd = "docs" }
all = { depends-on = ["check", { task = "test" }] }
words = { cmd = ["typos", "--format", "brief"] }
greet = { cmd = "echo {{ who }} {{ how }}", args = ["who", { arg = "how", default = "loudly" }] }

[feature.lint.tasks]
fmt = "typstyle --check ."

[target.linux-64.tasks]
bench = "hyperfine 'tt run'"
"""


def _run(line: str, files: dict[str, str] | None = None) -> tuple[list[tuple[str, ...]], list[str]]:
    """What `line` runs through pixi (each command's words, and the directory of each that moves), and the subjects
    of what is unknown."""
    return run_through({"pixi.toml": PIXI, **(files or {})}, line)


class PixiTests(unittest.TestCase):
    def test_a_task_runs_its_command(self) -> None:
        self.assertEqual(_run("pixi run test"), ([("tt", "run")], []))

    def test_dependencies_run_first_each_once(self) -> None:
        self.assertEqual(_run("pixi run check"), ([("scripts/compile.nu",), ("typos",)], []))
        commands, _ = _run("pixi run all")
        self.assertEqual(commands, [("scripts/compile.nu",), ("typos",), ("tt", "run")])

    def test_a_task_runs_in_its_directory(self) -> None:
        self.assertEqual(_run("pixi run docs")[0], [("typst", "compile", "manual.typ", "@docs")])

    def test_a_list_is_one_command(self) -> None:
        self.assertEqual(_run("pixi run words")[0], [("typos", "--format", "brief")])

    def test_arguments_fill_a_tasks_args_or_follow_its_command(self) -> None:
        self.assertEqual(_run("pixi run greet world")[0], [("echo", "world", "loudly")])
        self.assertEqual(_run("pixi run greet world softly")[0], [("echo", "world", "softly")])
        self.assertEqual(_run("pixi run test tests/arrows")[0], [("tt", "run", "tests/arrows")])

    def test_feature_and_platform_tasks_are_tasks(self) -> None:
        self.assertEqual(_run("pixi run -e lint fmt")[0], [("typstyle", "--check", ".")])
        self.assertEqual(_run("pixi run bench")[0], [("hyperfine", "tt run")])

    def test_a_program_that_is_no_task_runs_in_the_environment(self) -> None:
        self.assertEqual(_run("pixi run --frozen pytest -x")[0], [("pytest", "-x")])

    def test_the_tasks_of_a_pyproject(self) -> None:
        pyproject = {"py/pyproject.toml": '[tool.pixi.tasks]\nlint = "ruff check ."\n'}
        self.assertEqual(_run("cd py && pixi run lint", pyproject), ([("ruff", "check", ".", "@py")], []))

    def test_the_manifest_is_found_above_or_named(self) -> None:
        # A task runs where its manifest is, wherever pixi runs.
        self.assertEqual(_run("cd docs && pixi run test", {"docs/x.typ": ""})[0], [("tt", "run")])
        named = {"ci/pixi.toml": '[tasks]\nlint = "ruff check ."\n'}
        self.assertEqual(_run("pixi run --manifest-path ci/pixi.toml lint", named)[0], [("ruff", "check", ".", "@ci")])

    def test_an_unset_argument_is_unknown(self) -> None:
        self.assertEqual(_run("pixi run greet"), ([], ["the pixi task greet"]))

    def test_a_manifest_that_does_not_parse_is_unknown(self) -> None:
        self.assertEqual(_run("pixi run test", {"pixi.toml": "[tasks\n"}), ([], ["the pixi task test"]))

    def test_what_cannot_be_read_runs_as_a_program_or_nothing(self) -> None:
        # No manifest at all: the word is a program.
        with temp_project(github_job("ubuntu-latest", "pixi run lint")) as root:
            commands = [command.argv for command in make_context(root).facts.of(Command) if command.via]
        self.assertEqual(commands, [("lint",)])
        # A value that is no task, an args entry that names nothing, and dependencies that are undefined or circular.
        odd = (
            '[tasks]\nn = 3\na = { cmd = "echo {{ x }}", args = ["x", 7], depends-on = ["b", "zz"] }\n'
            'b = { cmd = "ls", depends-on = "a" }\n'
        )
        self.assertEqual(_run("pixi run a hi", {"pixi.toml": odd}), ([("ls",), ("echo", "hi")], []))
        # `pixi run` alone lists the tasks: nothing runs.
        self.assertEqual(_run("pixi run --frozen"), ([], []))


class TaskBodyTests(unittest.TestCase):
    """A task's command, in the manifest's directory or its `cwd`; an alias runs nothing of its own."""

    def test_the_command_runs_in_its_cwd_or_the_manifest_s_directory(self) -> None:
        origin = Origin(path="py/pixi.toml", at=("tasks", "t"))
        self.assertEqual(
            list(_body({"cmd": "pytest", "cwd": "tests"}, "py/pixi.toml", "t", ["-x"])),
            [Script(text="pytest -x", origin=origin, directory="py/tests")],
        )
        listed = list(_body({"cmd": ["pytest", "-q"]}, "py/pixi.toml", "t", []))
        self.assertEqual(listed, [Script(text="pytest -q", origin=origin, directory="py")])
        root = Origin(path="pixi.toml", at=("tasks", "t"))
        self.assertEqual(
            list(_body({"cmd": "ls"}, "pixi.toml", "t", [])), [Script(text="ls", origin=root, directory=".")]
        )
        self.assertEqual(list(_body({"depends-on": ["a"]}, "pixi.toml", "t", [])), [])

    def test_only_an_argument_s_name_is_interpolated(self) -> None:
        """Other template expressions stay as written (#863: not just's rule, where any is computed)."""
        origin = Origin(path="pixi.toml", at=("tasks", "t"))
        for cmd, text in (
            ("pytest {{ pixi.platform }} {{ x }}", "pytest {{ pixi.platform }} a"),
            ("echo {{ x | upper }}", "echo {{ x | upper }}"),
        ):
            with self.subTest(cmd=cmd):
                found = list(_body({"cmd": cmd, "args": ["x"]}, "pixi.toml", "t", ["a"]))
                self.assertEqual(found, [Script(text=text, origin=origin, directory=".")])

    def test_an_argument_with_no_value_leaves_the_task_unknown(self) -> None:
        task = {"cmd": "echo {{ name }}", "args": ["name"]}
        reason = "an argument it interpolates is not set"
        unknown = Unknown(origin=Origin(path="pixi.toml", at=("tasks", "t")), subject="the pixi task t", reason=reason)
        self.assertEqual(list(_body(task, "pixi.toml", "t", [])), [unknown])


class ManifestTests(unittest.TestCase):
    def test_the_named_manifest_from_where_pixi_runs_or_the_nearest_of_pixi_above(self) -> None:
        files = {
            "pixi.toml": "[project]\n",
            "app/pyproject.toml": "[project]\nname = 'app'\n",  # no pixi table: not pixi's
            "app/sub/m.toml": "[project]\n",
            "lib/pyproject.toml": "[tool.pixi.project]\n",
        }
        words = ("pixi", "run", "t")
        with temp_project(files) as root:
            context = make_context(root)
            run = Command(origin=Origin(path="ci.yml"), job="j", argv=words, line="pixi run t", directory="app/sub")
            self.assertEqual(
                (_manifest(context, run, None), _manifest(context, run, "m.toml")), ("pixi.toml", "app/sub/m.toml")
            )
            self.assertEqual(
                _manifest(context, Command(origin=Origin(path="ci.yml"), job="j", argv=words, line="pixi run t"), None),
                "pixi.toml",
            )
            in_lib = Command(origin=Origin(path="ci.yml"), job="j", argv=words, line="pixi run t", directory="lib")
            self.assertEqual(_manifest(context, in_lib, None), "lib/pyproject.toml")


class OutsideTests(unittest.TestCase):
    def test_a_run_outside_the_project_runs_none_of_its_tasks(self) -> None:
        with temp_project({"pixi.toml": PIXI}) as root:
            context = make_context(root)
            words = ("pixi", "run", "test")
            outside = Command(origin=Origin(path="ci.yml"), job="j", argv=words, line="pixi run test", directory="../x")
            inside = Command(origin=Origin(path="ci.yml"), job="j", argv=words, line="pixi run test")
            self.assertEqual((_pixi_run(outside, context), _pixi_run(inside, context) is not None), (None, True))
