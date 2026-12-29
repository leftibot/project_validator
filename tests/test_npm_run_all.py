"""npm-run-all (`npm-run-all`, `run-s`, `run-p`) runs package scripts by name or by pattern (upstream #735)."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.core import Status
from emptyproof.ecosystems.javascript import JAVASCRIPT_ECOSYSTEM, JS_LANGUAGES
from emptyproof.facts import Command, Facts, Unknown
from tests.support import GITHUB_WORKFLOW, ci, make_context, run_as, temp_project

SCRIPTS = {
    "lint": "eslint .",
    "format:check": "prettier --check .",
    "test:unit": "vitest run",
    "test:unit:slow": "vitest run slow",
    "test:e2e": "playwright test",
    "build": "tsc",
}
_RUNNERS = frozenset({"npm", "npx", "npm-run-all", "npm-run-all2", "run-s", "run-p", "cd"})


def _facts(step: str, package: str = "package.json", **scripts: str) -> Facts:
    """The facts of a project whose CI step is `step` and whose `package` has `SCRIPTS` and `scripts`."""
    files = {package: json.dumps({"scripts": {**SCRIPTS, **scripts}}), "index.js": "", **ci(step)}
    with temp_project(files) as root:
        return make_context(root).facts


def _runs(step: str, package: str = "package.json", **scripts: str) -> list[str]:
    """What the scripts `step` leads to run, without the package manager's and npm-run-all's own commands."""
    commands = _facts(step, package, **scripts).of(Command)
    return [" ".join(command.argv) for command in commands if command.via and command.argv[0] not in _RUNNERS]


class TaskTests(unittest.TestCase):
    def test_each_named_script_runs_as_npm_run_runs_it(self) -> None:
        for program in ("npm-run-all", "npm-run-all2", "run-s", "run-p", "npx run-p", "./node_modules/.bin/run-s"):
            with self.subTest(program=program):
                self.assertEqual(_runs(f"{program} lint format:check"), ["eslint .", "prettier --check ."])
        self.assertEqual(
            _runs("run-s build", prebuild="rimraf dist", postbuild="size-limit"), ["rimraf dist", "tsc", "size-limit"]
        )

    def test_a_script_that_runs_them_is_followed(self) -> None:
        runs = _runs("npm run ci-checks", **{"ci-checks": "npm-run-all lint format:check"})
        self.assertEqual(runs, ["eslint .", "prettier --check ."])

    def test_they_run_where_the_command_runs(self) -> None:
        self.assertEqual(_runs("cd web && run-s lint", "web/package.json"), ["eslint ."])
        self.assertEqual(_runs("run-s lint", "web/package.json"), [])

    def test_a_star_matches_within_a_segment_and_two_across_them(self) -> None:
        patterns = {
            "test:*": ["vitest run", "playwright test"],
            "test:**": ["vitest run", "vitest run slow", "playwright test"],
            "*": ["eslint .", "tsc"],
            "*:unit": ["vitest run"],
            "test:*:s*w": ["vitest run slow"],
            "t**": [],
            "lint*": ["eslint ."],
            "l.n*": [],
        }
        for pattern, expected in patterns.items():
            with self.subTest(pattern=pattern):
                self.assertEqual(_runs(f"run-p '{pattern}' format:check"), [*expected, "prettier --check ."])

    def test_a_pattern_that_matches_no_script_runs_none(self) -> None:
        self.assertEqual(_runs("run-s 'deploy:*' lint"), ["eslint ."])

    def test_a_name_that_is_no_script_stops_the_run_before_a_task_starts(self) -> None:
        self.assertEqual(_runs("run-s lint deploy"), [])
        # npm's own `restart` and `env` are allowed.
        self.assertEqual(_runs("run-s env restart lint"), ["eslint ."])

    def test_what_follows_a_space_in_a_task_is_given_to_each_script(self) -> None:
        self.assertEqual(_runs("run-s 'test:* -- --coverage'"), ["vitest run --coverage", "playwright test --coverage"])
        self.assertEqual(_runs("run-s ' lint src '"), ["eslint . src"])

    def test_options_and_their_values_are_no_tasks(self) -> None:
        steps = (
            "npm-run-all --max-parallel 2 --npm-path build --color-mode none -l lint",
            "npm-run-all -p lint -s --silent -cn --print-label",
            "run-p --max-parallel=2 lint",
        )
        for step in steps:
            with self.subTest(step=step):
                self.assertEqual(_runs(step), ["eslint ."])

    def test_words_after_a_bare_double_dash_are_no_tasks(self) -> None:
        self.assertEqual(_runs("run-s lint -- build --race '{1}'"), ["eslint ."])


class UnknownTests(unittest.TestCase):
    """What the files do not settle is unknown for JavaScript and TypeScript, and nothing is taken to run."""

    def _unknown(self, step: str) -> tuple[str, str, frozenset[str]]:
        facts = _facts(step)
        self.assertEqual(_runs(step), [])
        [unknown] = (found for found in facts.of(Unknown) if found.hides == "commands")
        self.assertEqual(unknown.origin.path, GITHUB_WORKFLOW)
        return unknown.subject, unknown.reason, unknown.languages

    def test_a_race_ends_tasks_before_they_finish(self) -> None:
        reason = "with --race the first task to pass ends the others"
        for step in ("run-p --race lint build", "run-p -r lint build", "npm-run-all -pr lint build", "run-p -lrc lint"):
            with self.subTest(step=step):
                program = step.split()[0]
                self.assertEqual(self._unknown(step), (f"the scripts {program} runs", reason, JS_LANGUAGES))

    def test_placeholders_and_other_patterns_are_not_read(self) -> None:
        for task in ("lint {1}", "lint:?", "test:[ue]*", "{lint,build}", "!lint", "test:@(unit|e2e)", "lint\\:x"):
            with self.subTest(task=task):
                reason = f"the task {task} has a placeholder or a pattern other than * and **"
                self.assertEqual(
                    self._unknown(f"run-s build '{task}'"), ("the scripts run-s runs", reason, JS_LANGUAGES)
                )

    def test_a_task_whose_arguments_do_not_split_is_not_read(self) -> None:
        facts = _facts("""run-s build "lint -- 'unclosed" """)
        [unknown] = (found for found in facts.of(Unknown) if found.hides == "commands")
        self.assertEqual(unknown.reason, "what it runs does not split into words: No closing quotation")

    def test_a_package_json_that_does_not_parse_hides_the_scripts(self) -> None:
        files = {"package.json": "{", "index.js": "", **ci("run-s lint")}
        with temp_project(files) as root:
            unknowns = [found for found in make_context(root).facts.of(Unknown) if found.hides == "commands"]
        self.assertEqual(
            [(found.origin.path, found.subject) for found in unknowns], [("package.json", "the scripts run-s runs")]
        )


class CheckTests(unittest.TestCase):
    def test_what_the_scripts_run_is_what_ci_runs(self) -> None:
        files = {
            "package.json": json.dumps({"scripts": {**SCRIPTS, "ci-checks": "npm-run-all lint format:check"}}),
            "index.js": "",
            "eslint.config.js": "export default [];\n",
            ".prettierrc": "{}\n",
            **ci("npm run ci-checks"),
        }
        for check in (static_analysis, code_formatting):
            with self.subTest(check=check.name):
                self.assertEqual(run_as(self, check, files, JAVASCRIPT_ECOSYSTEM).status, Status.PASS)


if __name__ == "__main__":
    unittest.main()
