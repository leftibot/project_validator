"""Which of the project's code a tool's run covers."""

from __future__ import annotations

import unittest

from project_validator.facts.tools import ToolRun, path_words
from tests.support import github_job, make_context, temp_project

PROJECT = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app.py": "", "tests/test_app.py": ""}


class ToolScopeTests(unittest.TestCase):
    def _scopes(self, command: str) -> set[tuple[str, ...]]:
        with temp_project({**PROJECT, **github_job("ubuntu-latest", command)}) as root:
            runs = make_context(root).facts.of(ToolRun)
            # ruff format also serves notebooks, in a separate run.
            return {run.scope for run in runs if run.tool == "ruff format" and "Python" in run.languages}

    def test_a_run_on_files_ci_wrote_covers_none_of_the_project(self) -> None:
        self.assertEqual(self._scopes("echo 'x = 1' > scratch.py && ruff format --check scratch.py"), {()})

    def test_a_run_on_a_file_that_is_not_there_is_no_run(self) -> None:
        """Neither the project's nor one the job writes (upstream #476)."""
        self.assertEqual(self._scopes("ruff format --check scratch.py"), set())

    def test_a_run_on_the_projects_files_or_directories_covers_them(self) -> None:
        commands = (
            "touch scratch.py && ruff format --check src/app.py scratch.py",
            "ruff format --check src",
            "ruff format --check",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self._scopes(command), {(".",)})

    def test_paths_start_after_an_interpreter_s_build_script_only(self) -> None:
        cases = {
            ("texlua", "build.lua", "check"): ("check",),
            ("texlua", "build.lua"): (),
            ("texlua",): (),
            ("lua", "-e", "print(1)", "src"): ("src",),
            # An option before the script takes it as its value, as for any option of an unlisted program.
            ("texlua", "-W", "build.lua", "check"): ("check",),
            # Only an interpreter runs its first word.
            ("luacheck", "a.lua", "b.lua"): ("a.lua", "b.lua"),
            # Only a first word is the script.
            ("texlua", "check", "b.lua"): ("check", "b.lua"),
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(path_words(argv), expected)

    def test_paths_start_after_the_subcommand_past_the_options_before_it(self) -> None:
        """An option before the subcommand takes the next word only when it takes a value (#829)."""
        cases = {
            ("cargo", "--verbose", "fmt", "src/lib.rs"): ("src/lib.rs",),
            ("cargo", "--verbose", "clippy", "src"): ("src",),
            ("cargo", "--config", "ci.toml", "--locked", "clippy", "src"): ("src",),
            ("cargo", "--color=always", "-Z", "x", "test", "tests"): ("tests",),
            ("go", "-C", "sub", "vet", "./pkg"): ("./pkg",),
            ("ruff", "--verbose", "check", "src"): ("src",),
            ("ruff", "--config", "ruff.toml", "check", "src"): ("src",),
            # A program whose options are not listed: any option written without `=` takes a value.
            ("npm", "--prefix", "web", "run", "lint"): ("lint",),
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(path_words(argv), expected)

    def test_paths_of_jq_and_yq_follow_their_filter(self) -> None:
        """Upstream #759: the filter, an option's values and a filter file are no paths; nor are the words after
        jq's `--args`."""
        cases = {
            ("jq", "-r", ".version", "package.json"): ("package.json",),
            ("jq", "."): (),
            ("jq", "--arg", "n", "v", "."): (),
            ("jq", "--arg", "n", "v", ".", "a.json"): ("a.json",),
            ("jq", ".", "a.json", "--argjson", "n", "1"): ("a.json",),
            ("jq", "-f", "q.jq", "a.json"): ("a.json",),
            ("jq", "--from-file=q.jq", "a.json"): ("a.json",),
            ("jq", "--indent=2", ".", "a.json"): ("a.json",),
            ("jq", "-n", "$ARGS", "--args", "a", "b"): (),
            ("yq", ".a"): (),
            ("yq", "-o", "json", ".a", "x.yaml"): ("x.yaml",),
            ("yq", "e", ".a", "x.yaml"): ("x.yaml",),
            ("yq", "eval-all", ".a"): (),
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(path_words(argv), expected)


class ToolsAskedTests(unittest.TestCase):
    def test_only_the_tools_of_the_projects_languages_and_formats_record_runs(self) -> None:
        """A multi-language tool's run is recorded for the project's languages only."""
        ci = github_job("ubuntu-latest", "cargo test", "ruff format --check src", "kcov coverage bats tests")
        with temp_project({**PROJECT, **ci}) as root:
            runs = make_context(root).facts.of(ToolRun)
        self.assertEqual({run.tool for run in runs}, {"ruff format"})
        self.assertTrue(all("Python" in run.languages for run in runs))
