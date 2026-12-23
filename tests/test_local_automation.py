"""Automation detected outside CI (`facts.local`): named in the headline, earning nothing, with how to automate it."""

from __future__ import annotations

import json
import re
import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.link_check import link_check
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Check, Result, Status
from project_validator.facts import PartlyRead
from project_validator.facts.local import LocalRun, local_commands
from project_validator.facts.practices import Requirement, advised
from project_validator.facts.tools import InertRun
from project_validator.runner import run_check
from tests.support import github_job, make_context, temp_project

_PACKAGE = {"name": "x", "devDependencies": {"prettier": "3"}, "scripts": {"format:check": "prettier --check ."}}
_FILES = {"src/a.js": "export const a = 1\n", ".prettierrc": "{}\n"}


def _package(**extra: object) -> dict[str, str]:
    return {"package.json": json.dumps({**_PACKAGE, **extra})}


# A husky hook beside files that are none, and lefthook hooks in every shape: only `pre-commit: lint` runs.
_HOOK_SHAPES = {
    "lefthook.yml": (
        "pre-commit:\n  commands:\n    lint:\n      run: make lint\n    bad: just-a-word\n"
        "pre-push:\n  parallel: true\n"
        "commit-msg: [a]\n"
        "post-checkout:\n  commands: [a]\n"
    ),
    ".lefthook.yml": "- a list\n",
    ".husky/pre-push": "npm test\n",
    ".husky/README": "x\n",
    "hooks/pre-commit": "x\n",
}


class LocalAutomationTests(unittest.TestCase):
    def test_a_script_ci_never_runs_is_named_in_the_headline(self) -> None:
        files = {**_FILES, **_package(), **github_job("ubuntu-latest", "node --version")}
        with temp_project(files) as root:
            result = run_check(code_formatting, make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("prettier runs only from the format:check script in package.json", result.message)
        self.assertIn("run that script in CI", " ".join(map(str, result.details)))
        # The detail says where it runs, as the headline does.
        self.assertIn(
            "prettier runs only from the format:check script in package.json, which CI never runs", result.details
        )

    def test_a_script_ci_runs_is_not_local(self) -> None:
        files = {**_FILES, **_package(), **github_job("ubuntu-latest", "npm ci", "npm run format:check")}
        with temp_project(files) as root:
            context = make_context(root)
            self.assertFalse(context.facts.of(LocalRun))
            self.assertEqual(run_check(code_formatting, context).status, Status.PASS)

    def test_a_makefile_target_named_scripts_is_not_a_package_script(self) -> None:
        """compiler-explorer: CI runs `make dist`, which needs a `scripts` target; reading its commands as package.json
        scripts crashed the extraction."""
        makefile = "dist: scripts\n\techo dist\n\nscripts:\n\tmkdir -p out/scripts\n"
        files = {**_FILES, **_package(), "Makefile": makefile, **github_job("ubuntu-latest", "make dist")}
        with temp_project(files) as root:
            result = run_check(code_formatting, make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("prettier runs only from the format:check script in package.json", result.message)

    def test_a_git_hook_is_named_and_earns_nothing(self) -> None:
        package = _package(scripts={}, **{"lint-staged": {"*.js": "prettier --check"}})
        files = {**_FILES, **package, **github_job("ubuntu-latest", "node --version")}
        with temp_project(files) as root:
            result = run_check(code_formatting, make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("prettier runs only from lint-staged (package.json) in a git hook", result.message)

    def test_husky_lefthook_and_lint_staged_commands_in_git_hooks_are_local(self) -> None:
        hook = "{}:\n  commands:\n    x:\n      run: {}\n"
        lefthook = hook.format("pre-commit", "prettier --check .") + hook.format("post-merge", "npm ci")
        files = {
            "lefthook.yml": lefthook,
            ".lintstagedrc.json": json.dumps({"*.js": ["eslint --fix", 5]}),
            ".husky/pre-push": "npm test\n",
            **github_job("ubuntu-latest", "true"),
        }
        with temp_project(files) as root:
            local = {(run.command.origin.path, run.command.line) for run in make_context(root).facts.of(LocalRun)}
        expected = {
            ("lefthook.yml", "sh -c prettier --check ."),
            (".lintstagedrc.json", "sh -c eslint --fix"),
            (".husky/pre-push", "sh .husky/pre-push"),
        }
        self.assertLessEqual(expected, local)
        self.assertNotIn(("lefthook.yml", "sh -c npm ci"), local)  # not a git hook it knows

    def test_each_git_hook_command_says_where_it_is_and_why(self) -> None:
        """Only a husky file named for a hook, and a lefthook hook's commands with a `run`; other shapes give none."""
        with temp_project(_HOOK_SHAPES) as root:
            context = make_context(root)
            found = [
                (command.origin.path, command.origin.at, command.argv, command.advisory)
                for command in local_commands(context, context.facts)
            ]
        why = "it runs only in a git hook ({}), on developers' machines"
        husky = (".husky/pre-push", ("local", "hook"), ("sh", ".husky/pre-push"), why.format(".husky/pre-push"))
        lint = ("local", "pre-commit", "lint")
        lefthook = ("lefthook.yml", lint, ("sh", "-c", "make lint"), why.format("lefthook.yml: pre-commit"))
        self.assertEqual(found, [husky, lefthook])

    def test_a_lefthook_file_that_does_not_parse_is_skipped_and_noted(self) -> None:
        """No crash (#834): its hooks are not read, the other local automation is."""
        for name in ("lefthook.yml", "lefthook.yaml", ".lefthook.yml"):
            files = {name: "pre-commit: [\n", ".husky/pre-push": "npm test\n", **github_job("ubuntu-latest", "true")}
            with self.subTest(name=name), temp_project(files) as root:
                facts = make_context(root).facts
                self.assertEqual([run.command.origin.path for run in facts.of(LocalRun)], [".husky/pre-push"])
                notes = [(fact.origin.path, fact.subject, fact.reason[:16]) for fact in facts.of(PartlyRead)]
                self.assertEqual(notes, [(name, f"the git hooks of {name}", "while parsing a ")])

    def test_pre_commit_that_pre_commit_ci_runs_is_not_local(self) -> None:
        config = "ci:\n  autofix_prs: false\nrepos: []\n"
        files = {".pre-commit-config.yaml": config, "a.py": "", **github_job("ubuntu-latest", "true")}
        with temp_project(files) as root:
            self.assertFalse(make_context(root).facts.of(LocalRun))

    def test_a_run_that_cannot_fail_ci_is_named_not_missing(self) -> None:
        files = {"docs/conf.py": 'project = "Shop"\nextensions = []\n', "docs/index.rst": "Shop\n====\n"}
        files |= github_job("ubuntu-latest", "sphinx-build -b linkcheck docs out || true")
        with temp_project(files) as root:
            result = run_check(link_check, make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("cannot fail CI (|| true)", result.message)
        self.assertIn("remove `|| true`", " ".join(map(str, result.details)))


_BIOME = {"biome.json": json.dumps({"files": {"includes": ["lib/**"]}})}
_CODE = {"lib/app.ts": "export const a = 1;\n", "tools/build.js": "const a = 1;\n"}
_LINTS = {"lint": "biome check . --write", "lint-check": "biome check . --error-on-warnings"}
_LINTED = {"package.json": json.dumps({"scripts": _LINTS}), **_BIOME, **_CODE}
_LINTED_IN_CI = {**_LINTED, **github_job("ubuntu-latest", "npm run lint-check")}
_LEFT_OUT = "its settings leave it no file of JavaScript to check: biome.json include: lib/**"
_HINT = "run eslint (or biome lint, deno lint or oxlint) in CI"
_ONLY_LOCAL = "runs only from the lint script in package.json, which CI never runs"


def _judged(check: Check, files: dict[str, str]) -> Result:
    with temp_project(files) as root:
        return run_check(check, make_context(root))


class LocalMakeTargetsTests(unittest.TestCase):
    def test_a_target_ci_makes_is_no_local_run_however_make_is_called(self) -> None:
        """make's own reader decides what CI makes (#848)."""
        makefile = {"Makefile": "all:\n\techo built\nlint:\n\tlizard src\n"}
        for line, local in (("echo", True), ("make -j lint", False), ("/usr/bin/make lint", False)):
            with self.subTest(line=line), temp_project({**makefile, **github_job("ubuntu-latest", line)}) as root:
                context = make_context(root)
                found = [command.argv for command in local_commands(context, context.facts)]
                self.assertEqual(found == [("make", "lint")], local)

    def test_what_each_makefile_leaves_to_developers_and_where_it_runs(self) -> None:
        """Each own makefile's checking targets that no CI make reaches, named case-blind; make with no goal makes
        the first target (#848)."""
        files = {
            "Makefile": "Lint:\n\tlizard src\ncheck:\n\tctest\n",
            "sub/Makefile": "test:\n\tctest\nbuild:\n\tcc a.c\n",
            "build.mk": "lint:\n\tlizard src\n",
        }
        runs = {
            "echo": [(("make", "Lint"), None), (("make", "check"), None), (("make", "test"), "sub")],
            "make": [(("make", "check"), None), (("make", "test"), "sub")],
            "make Lint; make check": [(("make", "test"), "sub")],
            "make -C sub": [(("make", "Lint"), None), (("make", "check"), None)],
        }
        for line, expected in runs.items():
            with self.subTest(line=line), temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
                context = make_context(root)
                found = [(command.argv, command.directory) for command in local_commands(context, context.facts)]
                self.assertEqual(found, expected)

    def test_a_make_target_left_to_developers_says_where_it_is_and_why(self) -> None:
        files = {"Makefile": "lint:\n\tlizard src\n", **github_job("ubuntu-latest", "echo")}
        with temp_project(files) as root:
            context = make_context(root)
            (command,) = local_commands(context, context.facts)
        self.assertEqual((command.origin.path, command.origin.at), ("Makefile", ("local", "targets", "lint")))
        self.assertEqual(command.advisory, "it runs only from make lint (Makefile), which CI never runs")


class LocalRunnersTests(unittest.TestCase):
    def test_tox_and_nox_are_left_to_developers_unless_ci_runs_them(self) -> None:
        files = {"tox.ini": "[tox]\n", "noxfile.py": "import nox\n"}
        runs = {
            "echo": [("tox",), ("nox",)],
            "tox -e lint": [("nox",)],
            "/usr/bin/nox": [("tox",)],
        }
        for line, expected in runs.items():
            with self.subTest(line=line), temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
                context = make_context(root)
                self.assertEqual([command.argv for command in local_commands(context, context.facts)], expected)

    def test_tox_left_to_developers_says_why(self) -> None:
        with temp_project({"tox.ini": "[tox]\n", **github_job("ubuntu-latest", "echo")}) as root:
            context = make_context(root)
            (command,) = local_commands(context, context.facts)
        self.assertEqual(command.advisory, "it runs only from tox (tox.ini), which CI never runs")


class LocalRunsThatCheckNothingTests(unittest.TestCase):
    """A local script's run is named only for the code it would check, and never as a run of CI's (upstream #751)."""

    def test_a_script_is_not_named_for_code_its_tool_s_settings_leave_out(self) -> None:
        result = _judged(compiler_warnings, _LINTED_IN_CI)
        self.assertEqual(
            result.message,
            "JavaScript: CI runs biome, but its settings leave it nothing to check; "
            "TypeScript: strict JavaScript linters are enabled: biome lint",
        )
        self.assertEqual(
            result.details,
            (
                f"JavaScript: {_HINT}",
                "JavaScript: biome lint is found but reaches none of the JavaScript files here",
                f"JavaScript: biome runs in CI but checks nothing ({_LEFT_OUT})",
            ),
        )

    def test_a_unit_of_another_language_is_not_told_of_the_language_left_out(self) -> None:
        unit = {"gen/package.json": json.dumps({"name": "gen"}), "gen/make.ts": "export const b = 2;\n"}
        result = _judged(compiler_warnings, {**_LINTED_IN_CI, **unit})
        self.assertEqual(
            [detail for detail in result.details if detail.startswith("TypeScript")],
            [
                f"TypeScript: gen: {_HINT}",
                "TypeScript: gen: biome lint is found but reaches none of the TypeScript files in gen",
            ],
        )

    def test_a_script_that_would_check_code_ci_s_run_does_not_reach_is_named(self) -> None:
        package = {"package.json": json.dumps({"scripts": {"lint": "biome check ."}})}
        result = _judged(compiler_warnings, {**package, **_CODE, **github_job("ubuntu-latest", "npx biome check lib")})
        self.assertEqual(
            result.details,
            (
                f"JavaScript: {_HINT}",
                "JavaScript: biome lint is found but reaches none of the JavaScript files here",
                f"JavaScript: biome lint {_ONLY_LOCAL}",
                "JavaScript: run that script in CI",
            ),
        )

    def test_a_script_ci_never_runs_is_no_run_of_ci_s(self) -> None:
        files = {**_LINTED, **github_job("ubuntu-latest", "npm test")}
        with temp_project(files) as root:
            context = make_context(root)
            result = run_check(static_analysis, context)
            self.assertEqual(context.facts.of(InertRun), ())
        configured = "biome is configured (biome.json) but does not run"
        self.assertEqual(result.message, f"JavaScript: {configured}; TypeScript: biome {_ONLY_LOCAL}")
        self.assertNotIn("checks nothing", " ".join(result.details))


if __name__ == "__main__":
    unittest.main()


class AdvisedTests(unittest.TestCase):
    """Why a requirement is met but not enforced, asked of a requirement made here."""

    STRICT = Requirement(name="strict", runs=re.compile(r"\blint\b"), hints=("--strict",))

    def _advised(self, step: str) -> str:
        with temp_project({"app.py": "x = 1\n", **github_job("ubuntu-latest", step)}) as root:
            return advised(self.STRICT, make_context(root).facts)

    def test_a_command_that_cannot_fail_says_why(self) -> None:
        self.assertEqual(self._advised("lint --strict . || true"), "|| true")

    def test_a_command_holding_none_of_the_hints_is_not_searched(self) -> None:
        self.assertEqual(self._advised("lint . || true"), "")

    def test_what_nothing_weakens_has_no_reason(self) -> None:
        self.assertEqual(self._advised("lint --strict ."), "")
