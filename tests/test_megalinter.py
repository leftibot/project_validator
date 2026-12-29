"""MegaLinter: which linters its flavor and settings run, and which of them can fail it (upstream #486)."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.core import Status
from emptyproof.facts import Command, Unknown
from emptyproof.tools.megalinter import FLAVORS, LINTERS
from tests.support import (
    GITHUB_WORKFLOW,
    claimed_by_a_known_tool,
    github_action_env,
    make_context,
    project_facts,
    temp_project,
)

# The C/C++ flavor with some descriptors enabled and some linters disabled (from amp-embedded-infra-lib).
AMP = (
    "ENABLE:\n  - ACTION\n  - CPP\n  - DOCKERFILE\n  - JSON\n  - MARKDOWN\n  - REPOSITORY\n  - SPELL\n  - XML\n"
    "  - YAML\nDISABLE_LINTERS:\n  - CPP_CPPCHECK\n  - REPOSITORY_SEMGREP\n  - SPELL_CSPELL\n"
    "DISABLE_ERRORS_LINTERS:\n  - SPELL_LYCHEE\n  - REPOSITORY_OSV_SCANNER\n"
    "CPP_CLANG_FORMAT_FILTER_REGEX_EXCLUDE: (external)\n"
)
_C_CPP = "oxsecurity/megalinter/flavors/c_cpp@f2fe8c1cba37091848df3e524066c8c23ef353ed"


def _workflow(uses: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    return github_action_env(uses, {"GITHUB_TOKEN": "${{ secrets.GITHUB_TOKEN }}", **(env or {})})


def _ran(files: Mapping[str, str]) -> dict[tuple[str, ...], str]:
    """Each command MegaLinter runs, with why it cannot fail the step ("" when it can)."""
    return {command.argv: command.advisory for command in project_facts(files).of(Command) if command.via}


def _programs(files: Mapping[str, str]) -> set[str]:
    return {argv[0] for argv in _ran(files)}


class MegaLinterTests(unittest.TestCase):
    def test_the_flavor_and_the_enabled_descriptors_less_the_disabled_linters_run(self) -> None:
        """The flavor's linters run, less disabled ones; those with errors disabled only report."""
        ran = _ran({".mega-linter.yml": AMP, **_workflow(_C_CPP)})
        self.assertEqual(ran[("clang-format", "--Werror", "--dry-run")], "")
        self.assertEqual(ran[("actionlint",)], "")
        self.assertEqual(ran[("hadolint",)], "")
        self.assertNotIn(("cppcheck", "--error-exitcode=1"), ran)
        self.assertNotIn("shellcheck", {argv[0] for argv in ran})
        self.assertIn("only reports", ran[("lychee", "--format", "detailed", "--no-progress")])
        self.assertIn("only reports", ran[("osv-scanner", "scan", "source")])
        # The flavor has no Python linters, even when they are enabled.
        self.assertNotIn("ruff", _programs({".mega-linter.yml": "ENABLE: [PYTHON, CPP]\n", **_workflow(_C_CPP)}))

    def test_clang_format_run_by_megalinter_enforces_the_formatting(self) -> None:
        files = {
            ".mega-linter.yml": AMP,
            ".clang-format": "BasedOnStyle: LLVM\n",
            "main.cpp": "int main() {}\n",
            **_workflow(_C_CPP),
        }
        with temp_project(files) as root:
            result = code_formatting.run(make_context(root))
        self.assertEqual(result.status, Status.PASS, result.message)

    def test_without_settings_every_linter_of_the_image_runs(self) -> None:
        for uses in ("oxsecurity/megalinter@v10", "megalinter/megalinter@v6", "docker://oxsecurity/megalinter:v10"):
            with self.subTest(uses=uses):
                self.assertTrue({"clang-format", "ruff", "shellcheck"} <= _programs(_workflow(uses)))
        python = _programs(_workflow("oxsecurity/megalinter/flavors/python@v10"))
        self.assertIn("ruff", python)
        self.assertNotIn("golangci-lint", python)
        self.assertIn("golangci-lint", _programs(_workflow("docker://oxsecurity/megalinter-go:v10")))

    def test_the_enable_and_disable_settings_choose_the_linters(self) -> None:
        """MegaLinter's order: ENABLE_LINTERS (unless DISABLE_LINTERS has priority), DISABLE_LINTERS, DISABLE, ENABLE,
        then VALIDATE_<…>; once any enabling setting is given, nothing else runs."""
        uses = "oxsecurity/megalinter@v10"
        cases: dict[str, tuple[set[str], set[str]]] = {
            "ENABLE_LINTERS: [PYTHON_RUFF, BASH_SHELLCHECK]\n": ({"ruff", "shellcheck"}, {"flake8", "clang-format"}),
            "ENABLE_LINTERS: PYTHON_RUFF,PYTHON_FLAKE8\nDISABLE_LINTERS: PYTHON_RUFF\n": ({"ruff", "flake8"}, set()),
            "ENABLE_LINTERS: [PYTHON_RUFF]\nDISABLE_LINTERS: [PYTHON_RUFF]\nENABLE_DISABLE_LINTERS_PRIORITY: disable\n"
            "ENABLE: [BASH]\n": ({"shellcheck"}, {"ruff"}),
            "DISABLE: [PYTHON]\n": ({"clang-format"}, {"ruff", "flake8"}),
            "ENABLE: [PYTHON]\nDISABLE: [PYTHON]\n": (set(), {"ruff", "clang-format"}),
            "VALIDATE_PYTHON_RUFF: true\n": ({"ruff"}, {"flake8", "clang-format"}),
            "VALIDATE_PYTHON: false\nVALIDATE_PYTHON_RUFF: true\n": (set(), {"ruff", "flake8", "clang-format"}),
            "VALIDATE_PYTHON: true\nVALIDATE_PYTHON_FLAKE8: false\n": ({"pylint"}, {"flake8", "clang-format"}),
        }
        for settings, (running, not_running) in cases.items():
            with self.subTest(settings=settings):
                programs = _programs({".mega-linter.yml": settings, **_workflow(uses)})
                self.assertTrue(running <= programs, programs)
                self.assertFalse(not_running & programs, programs)

    def test_the_environment_wins_over_the_configuration_file(self) -> None:
        files = {".mega-linter.yml": "ENABLE: [CPP]\n", **_workflow(_C_CPP, {"ENABLE": "BASH"})}
        programs = _programs(files)
        self.assertIn("shellcheck", programs)
        self.assertNotIn("clang-format", programs)

    def test_what_it_does_not_fail_on_only_reports(self) -> None:
        """Each *DISABLE_ERRORS* setting (and formatters by default) makes a linter only report; an error threshold
        still fails."""
        uses = "oxsecurity/megalinter@v10"
        shellcheck, shfmt = ("shellcheck", "--color=auto", "--external-sources"), ("shfmt", "-d")
        ruff = ("ruff", "check")
        cases: dict[str, tuple[set[tuple[str, ...]], set[tuple[str, ...]]]] = {
            "": ({shfmt}, {shellcheck, ruff}),
            "DISABLE_ERRORS: true\n": ({shellcheck, shfmt, ruff}, set()),
            "FORMATTERS_DISABLE_ERRORS: false\n": (set(), {shfmt, shellcheck}),
            "DISABLE_ERRORS_LINTERS: [BASH_SHELLCHECK]\n": ({shellcheck}, {ruff}),
            "ENABLE_ERRORS_LINTERS: [PYTHON_RUFF]\n": ({shellcheck}, {ruff}),
            "BASH_SHELLCHECK_DISABLE_ERRORS: true\n": ({shellcheck}, {ruff}),
            "BASH_DISABLE_ERRORS: true\nBASH_SHELLCHECK_DISABLE_ERRORS: false\n": ({shfmt}, {shellcheck}),
            "DISABLE_ERRORS: true\nPYTHON_RUFF_DISABLE_ERRORS_IF_LESS_THAN: 3\n": ({shellcheck}, {ruff}),
        }
        for settings, (reporting, failing) in cases.items():
            with self.subTest(settings=settings):
                ran = _ran({".mega-linter.yml": settings, **_workflow(uses)})
                self.assertTrue(all("MegaLinter only reports" in ran[argv] for argv in reporting), ran)
                self.assertTrue(all(ran[argv] == "" for argv in failing), ran)

    def test_the_runner_takes_its_flavor_and_settings_on_its_command_line(self) -> None:
        """`mega-linter-runner` takes the flavor and `-e` settings from its arguments, and reads MEGALINTER_CONFIG."""
        line = "npx mega-linter-runner --flavor python -e 'ENABLE=PYTHON' --env=MEGALINTER_CONFIG=ci/lint.yml"
        job = {"runs-on": "ubuntu-latest", "steps": [{"run": line}]}
        files = {
            GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": job}}),
            "ci/lint.yml": "DISABLE_LINTERS: [PYTHON_FLAKE8]\n",
            ".mega-linter.yml": "ENABLE: [BASH]\n",
        }
        programs = _programs(files)
        self.assertIn("ruff", programs)
        self.assertFalse({"flake8", "shellcheck"} & programs, programs)

    def test_a_configuration_found_in_the_config_folder_is_read(self) -> None:
        files = {".config/megalinter.yaml": "ENABLE_LINTERS: [PYTHON_RUFF]\n", **_workflow("oxsecurity/megalinter@v10")}
        self.assertEqual(_programs(files), {"ruff"})
        # An empty configuration, or a missing one MEGALINTER_CONFIG names, leaves every setting to its default.
        files = {".mega-linter.yml": "", **_workflow("oxsecurity/megalinter@v10")}
        self.assertIn("ruff", _programs(files))
        files = {".mega-linter.yml": "ENABLE: [BASH]\n", **_workflow(_C_CPP, {"MEGALINTER_CONFIG": "lint.yml"})}
        self.assertIn("clang-format", _programs(files))

    def test_settings_it_cannot_read_are_unknown(self) -> None:
        cases = {
            "a configuration that does not parse": ({".mega-linter.yml": "ENABLE: [\n"}, {}, "does not parse"),
            "one that is no mapping": ({".mega-linter.yml": "- ENABLE\n"}, {}, "is not a mapping"),
            "one that extends another": ({".mega-linter.yml": "EXTENDS: https://x/y.yml\n"}, {}, "extends"),
            "a remote configuration": ({}, {"MEGALINTER_CONFIG": "https://x/lint.yml"}, "is not read"),
        }
        for name, (files, env, reason) in cases.items():
            with self.subTest(name):
                facts = project_facts({**files, **_workflow("oxsecurity/megalinter@v10", env)})
                [unknown] = facts.of(Unknown)
                self.assertEqual(unknown.subject, "the linters MegaLinter runs")
                self.assertIn(reason, unknown.reason)
                self.assertFalse([command for command in facts.of(Command) if command.via])

    def test_a_flavor_it_does_not_know_is_unknown(self) -> None:
        job = {"runs-on": "ubuntu-latest", "steps": [{"run": "npx mega-linter-runner -f mine"}]}
        [unknown] = project_facts({GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": job}})}).of(Unknown)
        self.assertEqual(unknown.reason, "its flavor mine is not one MegaLinter 10 has")

    def test_every_flavors_linters_are_listed(self) -> None:
        for flavor, linters in FLAVORS.items():
            with self.subTest(flavor=flavor):
                self.assertTrue(linters <= LINTERS.keys(), linters - LINTERS.keys())

    def test_every_linter_is_a_tool_the_validator_knows(self) -> None:
        """Each command MegaLinter runs is a known tool, except jscpd (the copy-paste check reads it)."""
        for name, argv in LINTERS.items():
            if name == "COPYPASTE_JSCPD":
                continue
            with self.subTest(name=name):
                self.assertTrue(claimed_by_a_known_tool(argv), argv)


if __name__ == "__main__":
    unittest.main()
