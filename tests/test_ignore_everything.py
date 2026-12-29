"""Settings that leave a tool nothing to check (upstream #477), named in the result.

An ignore covering every file (`.prettierignore` holding `*`) or a configuration turning every rule off
(`cppcheck --suppress='*'`) makes the run check nothing.
"""

from __future__ import annotations

import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.copy_paste_detection import copy_paste_detection
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.checks.type_checking import type_checking
from emptyproof.core import Status
from emptyproof.facts.tools import InertRun, ToolRun
from tests.support import checked_with_steps, facts_with_steps, said

JS = {"package.json": '{"name": "koa"}', "lib/application.js": "module.exports = 1\n"}
JULIA = {"Project.toml": 'name = "Distances"\nuuid = "b4f34e82-e78d-54a5-968a-f98e89d6e8f7"\n', "src/Distances.jl": ""}
PYTHON = {"pyproject.toml": "[project]\nname = 'microblog'\n", "app/__init__.py": "x = 1\n"}
RUBY = {"Gemfile": "source 'https://rubygems.org'\n", "lib/sinatra.rb": "module Sinatra; end\n"}
OCAML = {"dune-project": "(lang dune 3.0)\n", "lib/dune": "(library (name angstrom))\n", "lib/angstrom.ml": ""}
SWIFT = {"Package.swift": "// swift-tools-version:5.9\nimport PackageDescription\n", "Sources/SnapKit/View.swift": ""}
GO = {"go.mod": "module listmonk\n", "main.go": "package main\n"}
CPP = {"src/cxxopts.cpp": "int main() { return 0; }\n", "include/cxxopts.hpp": "#pragma once\n"}
LUA = {"lua/Comment/init.lua": "return {}\n", "Comment.nvim-scm-1.rockspec": 'package = "Comment.nvim"\n'}
JSCPD_IGNORING = '{"ignore": ["**/*"], "threshold": 5}'
JULIA_FORMAT = "julia -e 'using JuliaFormatter; format(\".\") || exit(1)'"


# (check, the project, the settings file and what it holds (or none), the step, the setting the result names)
IGNORES = (
    (code_formatting, JS, (".prettierignore", "*\n"), "npx prettier --check .", ".prettierignore"),
    (code_formatting, JULIA, (".JuliaFormatter.toml", 'ignore = ["*"]\n'), JULIA_FORMAT, ".JuliaFormatter.toml"),
    (static_analysis, PYTHON, None, "ruff check --exclude '*.py' .", "--exclude"),
    (code_formatting, PYTHON, None, "ruff format --check --exclude '*.py' .", "--exclude"),
    (static_analysis, RUBY, (".rubocop.yml", "AllCops:\n  Exclude: ['**/*']\n"), "bundle exec rubocop", ".rubocop.yml"),
)
DISABLED = (
    (code_formatting, OCAML, (".ocamlformat", "version = 0.26.2\ndisable = true\n"), "dune build @fmt", "disable"),
    (static_analysis, GO, (".golangci.yml", "version: '2'\nlinters:\n  default: none\n"), "golangci-lint run", "none"),
    (static_analysis, SWIFT, (".swiftlint.yml", "only_rules: []\n"), "swiftlint --strict", "only_rules"),
    (static_analysis, CPP, None, "cppcheck --suppress='*' --error-exitcode=1 src include", "--suppress=*"),
    (
        type_checking,
        LUA,
        (".luarc.json", '{"diagnostics": {"enable": false}}'),
        "lua-language-server --check .",
        "diagnostics.enable",
    ),
)


def _files(files: dict[str, str], setting: tuple[str, str] | None) -> dict[str, str]:
    return {**files, **dict([setting])} if setting else files


def _unmasked(line: str) -> str:
    return line.replace(" --exclude '*.py'", "").replace(" --suppress='*'", "")


class IgnoreEverythingTests(unittest.TestCase):
    def test_an_ignore_that_covers_every_file_leaves_the_run_no_reach(self) -> None:
        for check, files, setting, line, named in IGNORES:
            with self.subTest(line=line, setting=setting):
                result = checked_with_steps(check, _files(files, setting), line)
                self.assertNotEqual(result.status, Status.PASS, result)
                self.assertIn(named, said(result), result)

    def test_the_same_run_without_it_reaches_the_code(self) -> None:
        for check, files, _, line, _ in IGNORES:
            with self.subTest(line=line):
                self.assertEqual(checked_with_steps(check, files, _unmasked(line)).status, Status.PASS)

    def test_an_ignore_of_part_of_the_code_leaves_the_rest(self) -> None:
        files = {**JS, "vendor.js": "", ".prettierignore": "dist/\nvendor.js\n"}
        self.assertEqual(checked_with_steps(code_formatting, files, "npx prettier --check .").status, Status.PASS)

    def test_an_include_of_its_own_folder_reaches_all_of_it(self) -> None:
        """A tsconfig.json with `"include": ["."]`."""
        files = {
            "napi/package.json": '{"name": "napi", "scripts": {"test": "tsc --noEmit"}}',
            "napi/tsconfig.json": '{"include": ["."], "exclude": ["node_modules"]}',
            "napi/index.ts": "export const x = 1\n",
        }
        facts = facts_with_steps(files, "cd napi && npm test")
        self.assertEqual([run.tool for run in facts.of(InertRun)], [])
        self.assertEqual([run.tool for run in facts.of(ToolRun)], ["tsc"])


class EveryRuleOffTests(unittest.TestCase):
    def test_a_configuration_that_turns_every_rule_off_checks_nothing(self) -> None:
        for check, files, setting, line, named in DISABLED:
            with self.subTest(line=line, setting=setting):
                result = checked_with_steps(check, _files(files, setting), line)
                self.assertNotEqual(result.status, Status.PASS, result)
                self.assertIn("checks nothing", said(result), result)
                self.assertIn(named, said(result), result)

    def test_the_same_run_with_rules_on_checks(self) -> None:
        on = {
            ".ocamlformat": "version = 0.26.2\n",
            ".golangci.yml": "version: '2'\nlinters:\n  default: standard\n",
            ".swiftlint.yml": "only_rules: [force_cast]\n",
            ".luarc.json": '{"diagnostics": {"enable": true}}',
        }
        for check, files, setting, line, _ in DISABLED:
            with self.subTest(line=line):
                found = {**files, setting[0]: on[setting[0]]} if setting else files
                self.assertEqual(checked_with_steps(check, found, _unmasked(line)).status, Status.PASS)


# (check, the project, the settings file and what it holds, the step, the tool CI runs)
SETTLED = (
    (
        static_analysis,
        RUBY,
        (".rubocop.yml", "AllCops:\n  Exclude: ['**/*']\n"),
        "bundle exec rubocop",
        "RuboCop",
    ),
    (code_formatting, JS, (".prettierignore", "*\n"), "npx prettier --check .", "prettier"),
    (
        code_formatting,
        OCAML,
        (".ocamlformat", "version = 0.26.2\ndisable = true\n"),
        "dune build @fmt",
        "ocamlformat",
    ),
    (
        static_analysis,
        GO,
        (".golangci.yml", "version: '2'\nlinters:\n  default: none\n"),
        "golangci-lint run",
        "golangci-lint",
    ),
    (copy_paste_detection, JS, (".jscpd.json", JSCPD_IGNORING), "npx jscpd .", "jscpd"),
)


class MessageTests(unittest.TestCase):
    """The result says the tool runs but its settings leave it nothing to check."""

    def test_the_message_says_ci_runs_the_tool_but_its_settings_leave_it_nothing(self) -> None:
        for check, files, setting, line, tool in SETTLED:
            with self.subTest(tool=tool):
                result = checked_with_steps(check, _files(files, setting), line)
                self.assertIn(f"CI runs {tool}, but its settings leave it nothing to check", said(result), result)
                self.assertNotIn("does not run", said(result), result)


class CopyPasteDetectionTests(unittest.TestCase):
    def test_a_jscpd_configuration_that_ignores_everything_is_not_enforced(self) -> None:
        """A jscpd configuration ignoring every file."""
        files = {**JS, ".jscpd.json": JSCPD_IGNORING}
        result = checked_with_steps(copy_paste_detection, files, "npx jscpd .")
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn(".jscpd.json", said(result), result)
        self.assertEqual(checked_with_steps(copy_paste_detection, JS, "npx jscpd --threshold 5 .").status, Status.PASS)


if __name__ == "__main__":
    unittest.main()
