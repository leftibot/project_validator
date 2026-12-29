"""What a GitHub job runs where another repository is checked out: outside the project (upstream #742). A job that
checks out only other repositories is no platform the project is built on (upstream #746)."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from emptyproof.checks.static_analysis import static_analysis
from emptyproof.ci.github_actions import workflow_facts
from emptyproof.core import Status
from emptyproof.facts import Command, Unknown
from tests.support import ci_jobs, make_context, run_check, temp_project

OWN = {"uses": "actions/checkout@v4"}
ORIGIN = {".git/config": '[remote "origin"]\n\turl = https://github.com/Octo/app.git\n'}
PROJECT = {"pyproject.toml": "[project]\nname = 'app'\nversion = '1'\n", "app.py": "x = 1\n"}
MAKEFILE = {"Makefile": "lint:\n\truff check .\n"}


def _other(repository: str = "octo/infra", **inputs: str) -> dict[str, object]:
    """A step checking `repository` out, to the workspace root unless `inputs` name a `path`."""
    return {"uses": "actions/checkout@v4", "with": {"repository": repository, **inputs}}


def _workflow(*steps: str | Mapping[str, object]) -> dict[str, str]:
    parsed = [{"run": step} if isinstance(step, str) else step for step in steps]
    workflow = {"on": "pull_request", "jobs": {"test": {"runs-on": "ubuntu-latest", "steps": parsed}}}
    return {".github/workflows/ci.yml": json.dumps(workflow)}


def _ran(files: Mapping[str, str]) -> tuple[dict[tuple[str, ...], str | None], list[str]]:
    """Where each command runs, and what was not read."""
    with temp_project({**PROJECT, **files}) as root:
        facts = make_context(root).facts
    return {command.argv: command.directory for command in facts.of(Command)}, [u.subject for u in facts.of(Unknown)]


class WorkspaceRootTests(unittest.TestCase):
    def test_a_make_target_there_is_the_other_repositorys(self) -> None:
        ran, unknown = _ran({**MAKEFILE, **_workflow(_other(), "make ce", "make lint")})
        self.assertEqual(ran, {("make", "ce"): "/", ("make", "lint"): "/"})
        self.assertEqual(unknown, [])

    def test_a_tool_there_checks_none_of_the_project(self) -> None:
        result = run_check(static_analysis, {**PROJECT, **_workflow(_other(), "ruff check .")})
        self.assertEqual((result.status, result.message), (Status.FAIL, "no static analyzer runs"))

    def test_a_folder_below_it_is_the_other_repositorys_too(self) -> None:
        here = {"run": "ruff format .", "working-directory": "."}
        ran, _ = _ran(_workflow(_other(), "cd tools && ruff check .", here))
        self.assertEqual((ran[("ruff", "check", ".")], ran[("ruff", "format", ".")]), ("/tools", "/"))

    def test_a_folder_a_variable_names_is_left_as_written(self) -> None:
        ran, _ = _ran(_workflow(_other(), "cd $BUILD_DIR && ctest"))
        self.assertEqual(ran[("ctest",)], "$BUILD_DIR")

    def test_the_root_is_the_projects_before_the_checkout_and_after_its_own(self) -> None:
        steps = _workflow(OWN, "make lint", _other(), "make ce", OWN, "ruff format /srv/copy")
        ran, _ = _ran({**MAKEFILE, **steps})
        found = (ran[("make", "lint")], ran[("make", "ce")], ran[("ruff", "format", "/srv/copy")])
        self.assertEqual(found, (None, "/", None))
        self.assertIn(("ruff", "check", "."), ran)

    def test_a_repository_an_expression_names_may_be_the_projects(self) -> None:
        for repository in ("${{ github.repository }}", "${{ github.event.pull_request.head.repo.full_name }}", " "):
            with self.subTest(repository=repository):
                ran, _ = _ran({**MAKEFILE, **_workflow(_other(repository), "make lint")})
                self.assertIn(("ruff", "check", "."), ran)

    def test_the_projects_own_name_is_the_project(self) -> None:
        steps = _workflow(_other("octo/App"), "make lint")
        self.assertIn(("ruff", "check", "."), _ran({**MAKEFILE, **ORIGIN, **steps})[0])
        self.assertNotIn(("ruff", "check", "."), _ran({**MAKEFILE, **steps})[0])
        self.assertNotIn(("ruff", "check", "."), _ran({**MAKEFILE, **ORIGIN, **_workflow(_other(), "make lint")})[0])


class FolderTests(unittest.TestCase):
    def test_a_command_in_another_repositorys_folder_runs_outside_the_project(self) -> None:
        there = {"run": "ruff check .", "working-directory": "./infra/tools"}
        ran, _ = _ran(_workflow(OWN, _other(path="infra"), "cd infra && make ce", there, "make lint"))
        outside = {("cd", "infra"): "/infra", ("make", "ce"): "/infra", ("ruff", "check", "."): "/infra/tools"}
        self.assertEqual(ran, {**outside, ("make", "lint"): None})

    def test_the_folder_is_the_same_however_its_path_is_written(self) -> None:
        for written in ("./infra", "infra/", " infra "):
            with self.subTest(written=written):
                ran, _ = _ran(_workflow(OWN, _other(path=written), "cd infra && ruff check ."))
                self.assertEqual(ran[("ruff", "check", ".")], "/infra")

    def test_the_folder_s_name_is_kept_whole(self) -> None:
        ran, _ = _ran(_workflow(OWN, _other(path="UNIX/"), "cd UNIX && ruff check ."))
        self.assertEqual(ran[("ruff", "check", ".")], "/UNIX")

    def test_a_workflow_read_without_its_project_takes_a_named_repository_as_another(self) -> None:
        path = ".github/workflows/ci.yml"
        found = workflow_facts(path, json.loads(_workflow(_other(), "make ce")[path]))
        self.assertEqual(
            [(fact.argv, fact.directory) for fact in found if isinstance(fact, Command)], [(("make", "ce"), "/")]
        )

    def test_a_tool_there_checks_none_of_the_project(self) -> None:
        steps = _workflow(OWN, _other(path="infra"), "cd infra && ruff check .")
        result = run_check(static_analysis, {**PROJECT, **steps})
        self.assertEqual((result.status, result.message), (Status.FAIL, "no static analyzer runs"))

    def test_a_folder_that_only_starts_with_its_name_is_not_it(self) -> None:
        ran, _ = _ran(_workflow(OWN, _other(path="infra"), "cd infrastructure && ruff check ."))
        self.assertEqual(ran[("ruff", "check", ".")], "infrastructure")

    def test_a_folder_an_expression_names_is_not_known(self) -> None:
        there = {"run": "ruff check .", "working-directory": "${{ inputs.folder }}"}
        ran, _ = _ran(_workflow(OWN, _other(path="${{ inputs.folder }}"), there))
        self.assertEqual(ran[("ruff", "check", ".")], "${{ inputs.folder }}")

    def test_a_command_there_keeps_its_words_as_written(self) -> None:
        project = {"uses": "actions/checkout@v4", "with": {"repository": "${{ github.repository }}", "path": "source"}}
        steps = _workflow(project, _other(path="infra"), "cd infra && ./lint.sh ../source/ci", "make -C source lint")
        ran, _ = _ran({**MAKEFILE, **steps})
        self.assertEqual(ran[("./lint.sh", "../source/ci")], "/infra")
        self.assertIn(("ruff", "check", "."), ran)

    def test_the_project_checked_out_to_a_folder_is_read_beside_another_at_the_root(self) -> None:
        project = {"uses": "actions/checkout@v4", "with": {"path": "source"}}
        steps = _workflow(_other(), project, "make ce", "make -C source lint", "cd source && ruff format .")
        ran, unknown = _ran({**MAKEFILE, **steps})
        found = (ran[("make", "ce")], ran[("make", "-C", ".", "lint")], ran[("ruff", "format", ".")])
        self.assertEqual(found, ("/", None, None))
        self.assertIn(("ruff", "check", "."), ran)
        self.assertEqual(unknown, [])


class OwnFolderTests(unittest.TestCase):
    """What a job runs where it checked the project out to a folder is read as at the project's root."""

    def _ran(self, *steps: str | Mapping[str, object]) -> dict[tuple[str, ...], str | None]:
        project = {"uses": "actions/checkout@v4", "with": {"path": "source"}}
        return _ran(_workflow(project, *steps))[0]

    def test_a_folder_below_it_is_the_project_s(self) -> None:
        self.assertEqual(self._ran("cd source/tools && ruff check .")[("ruff", "check", ".")], "tools")

    def test_an_option_a_variable_and_an_absolute_path_are_kept_as_written(self) -> None:
        ran = self._ran('cd source/tools && cc -Iinclude/ "$OUT/" /usr/lib/ x.c')
        self.assertEqual(ran[("cc", "-Iinclude/", "$OUT/", "/usr/lib/", "x.c")], "tools")

    def test_a_path_outside_it_is_kept_as_written(self) -> None:
        there = {"run": "./run.sh ../source/ci/test.sh", "working-directory": "build"}
        self.assertEqual(self._ran(there)[("./run.sh", "../ci/test.sh")], "build")

    def test_the_folder_written_with_a_trailing_slash_is_it(self) -> None:
        self.assertIn(("a.sh",), self._ran({"run": "./a.sh", "working-directory": "source/"}))


class PlatformTests(unittest.TestCase):
    """A job has none of the project's sources when every checkout it makes is of another repository."""

    def _platforms(self, *steps: str | Mapping[str, object]) -> int:
        return len(ci_jobs({**ORIGIN, "hello.c": "int x;\n", **_workflow(*steps)}))

    def test_a_job_that_checks_out_only_other_repositories_is_no_platform(self) -> None:
        cases: dict[str, tuple[str | Mapping[str, object], ...]] = {
            "compiler-explorer: the other repository's own make": (_other(), "make ce", "bin/ce check"),
            "two other repositories": (_other(), _other("octo/tools", path="tools"), "make ce"),
            "to a folder": (_other(path="infra"), "make -C infra ce"),
        }
        for name, steps in cases.items():
            with self.subTest(name):
                self.assertEqual(self._platforms(*steps), 0)

    def test_a_job_that_may_have_the_project_is_one(self) -> None:
        elsewhere = {"uses": "actions/checkout@v4", "with": {"path": "${{ env.SOURCES }}"}}
        cases: dict[str, tuple[str | Mapping[str, object], ...]] = {
            "no checkout: it may test what another job built": ("make",),
            "its own": (OWN, "make"),
            "its own beside another": (_other(path="infra"), OWN, "make"),
            "its own to a folder an expression names": (_other(), elsewhere, "make"),
            "its own by name, in other letter case": (_other("octo/APP"), "make"),
            "its own by expression": (_other("${{ github.repository }}"), "make"),
            "a repository an expression names": (_other("${{ inputs.repository }}"), "make"),
            "a blank name": (_other(" "), "make"),
        }
        for name, steps in cases.items():
            with self.subTest(name):
                self.assertEqual(self._platforms(*steps), 1)


if __name__ == "__main__":
    unittest.main()
