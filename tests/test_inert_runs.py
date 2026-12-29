"""Inert runs (upstream #476): a command that names a tool but checks no code (`bats --version`) satisfies no check."""

from __future__ import annotations

import dataclasses
import json
import unittest
from collections.abc import Mapping

from project_validator.checks.copy_paste_detection import copy_paste_detection
from project_validator.checks.coverage import coverage
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.core import Check, Result, Status
from project_validator.facts import Command, Facts, Unknown
from project_validator.facts.analysis import ANALYSIS, CHECKS
from project_validator.facts.repository import RepositoryFiles
from project_validator.facts.tools import InertRun, ToolRun, build_trees, known_tools, tool_runs
from project_validator.questions.tooling import ToolAnswer, aspect_answers
from tests.support import GITHUB_WORKFLOW, command, make_context, product_result, said, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app.py": "x = 1\n"}


def _workflow(*runs: str, on: object = None) -> dict[str, str]:
    steps: list[Mapping[str, object]] = [{"run": run} for run in runs]
    triggers = {} if on is None else {"on": on}
    return {GITHUB_WORKFLOW: json.dumps({**triggers, "jobs": {"check": {"runs-on": "ubuntu-latest", "steps": steps}}})}


class InertRunTests(unittest.TestCase):
    def test_a_command_that_only_prints_the_tool_s_version_or_help_is_no_run(self) -> None:
        runs = ("ruff check --version", "mypy --help", "pytest --cov --cov-branch --version")
        with temp_project({**PYTHON, **_workflow(*runs)}) as root:
            facts = make_context(root).facts
        self.assertEqual(facts.of(ToolRun), ())
        inert = {(run.tool, run.reason) for run in facts.of(InertRun)}
        self.assertIn(("ruff check", "it only prints its version"), inert)
        self.assertIn(("mypy", "it only prints its help"), inert)

    def test_an_option_that_only_lists_is_inert_for_the_program_it_lists_for(self) -> None:
        with temp_project({**PYTHON, **_workflow("pytest --cov --cov-branch --collect-only")}) as root:
            facts = make_context(root).facts
        self.assertEqual(facts.of(ToolRun), ())
        self.assertIn(("pytest", "it only lists the tests"), {(run.tool, run.reason) for run in facts.of(InertRun)})

    def test_an_option_that_lists_for_one_program_is_read_as_the_others_read_it(self) -> None:
        """`lcov --list` reads a coverage report, and can fail CI on it."""
        files = {**PYTHON, **_workflow("lcov --list cov.info --fail-under-branches 80")}
        with temp_project(files) as root:
            self.assertEqual(make_context(root).facts.of(InertRun), ())

    def test_an_info_flag_after_the_separator_is_the_program_s_own_argument(self) -> None:
        with temp_project({**PYTHON, **_workflow("ruff check . -- --version")}) as root:
            self.assertEqual([run.tool for run in make_context(root).facts.of(ToolRun)], ["ruff check"])

    def test_the_finding_says_the_tool_runs_but_checks_nothing(self) -> None:
        with temp_project({**PYTHON, **_workflow("ruff check --version")}) as root:
            result = static_analysis.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("ruff check runs in CI but checks nothing (it only prints its version)", result.details, result)


class BesideARealRunTests(unittest.TestCase):
    """A tool CI really runs is not said to check nothing for its version print: the line about the run that cannot
    fail CI says what is the matter (upstream #769: OpenStudio prints cppcheck's version, then runs it after merge)."""

    MERGED: Mapping[str, object] = {"push": {"branches": ["main"]}}
    LATE = "it runs only after merge (on: push)"
    TESTS: Mapping[str, str] = {"tests/test_app.py": "def test_a():\n    pass\n"}

    def _details(self, check: Check, on: object, *runs: str) -> tuple[str, ...]:
        with temp_project({**PYTHON, **self.TESTS, **_workflow(*runs, on=on)}) as root:
            return product_result(check.run(make_context(root))).details

    def _inert(self, tool: str) -> str:
        return f"{tool} runs in CI but checks nothing (it only prints its version)"

    def test_a_run_that_cannot_fail_ci_stands_alone(self) -> None:
        for on, run, why in (
            ("pull_request", "ruff check . || true", "|| true"),
            (self.MERGED, "ruff check .", self.LATE),
        ):
            with self.subTest(run=run, on=on):
                details = self._details(static_analysis, on, "ruff check --version", run)
                self.assertIn(f"ruff check runs in CI but cannot fail it ({why})", details)
                self.assertNotIn(self._inert("ruff check"), details)

    def _answer(
        self, language: str, files: Mapping[str, str], *runs: str, auxiliary: tuple[str, ...] = ()
    ) -> ToolAnswer:
        with temp_project({**files, **_workflow(*runs, on="pull_request")}) as root:
            [answer] = aspect_answers(ANALYSIS, CHECKS)(language, make_context(root, auxiliary=auxiliary).facts).units
        return answer

    def test_a_run_that_can_fail_ci_is_no_version_print_either(self) -> None:
        answer = self._answer("Python", PYTHON, "ruff check --version", "ruff check src")
        self.assertEqual(([ran.name for ran in answer.runs], answer.inert), (["ruff check"], ()))

    def test_a_run_in_the_auxiliary_code_asked_about_counts_for_it(self) -> None:
        files = {**PYTHON, "src/app.py": "x = 1\n" * 6, "examples/demo.sh": "#!/bin/sh\necho hi\n"}
        runs = ("shellcheck --version", "cd examples && shellcheck demo.sh || true")
        answer = self._answer("Shell", files, *runs, auxiliary=("example",))
        self.assertEqual(
            (answer.auxiliary, answer.advisory, answer.inert), (("example",), (("shellcheck", "|| true"),), ())
        )

    def test_another_tool_s_run_leaves_the_version_print_said(self) -> None:
        details = self._details(static_analysis, "pull_request", "ruff check --version", "pylint src || true")
        self.assertIn(self._inert("ruff check"), details)
        self.assertIn("pylint runs in CI but cannot fail it (|| true)", details)

    def test_coverage_measured_only_after_merge_stands_alone(self) -> None:
        late = "pytest --cov --cov-branch --cov-fail-under=90"
        details = self._details(coverage, self.MERGED, "pytest --cov --cov-branch --version", late)
        self.assertIn(f"pytest-cov runs in CI but cannot fail it ({self.LATE})", details)
        self.assertNotIn(self._inert("pytest-cov"), details)

    def test_coverage_measured_with_no_threshold_stands_alone(self) -> None:
        runs = ("pytest --cov --cov-branch --version", "pytest --cov --cov-branch")
        with temp_project({**PYTHON, **self.TESTS, **_workflow(*runs, on=self.MERGED)}) as root:
            result = coverage.run(make_context(root))
        self.assertIn("no threshold fails CI when it falls", result.message)
        self.assertNotIn(self._inert("pytest-cov"), result.details)

    def test_a_run_only_developers_make_leaves_the_version_print_said(self) -> None:
        """CI still only prints the version: the script's run is no run of CI's."""
        files = {
            **PYTHON,
            "package.json": json.dumps({"name": "app", "version": "1.0.0", "scripts": {"lint": "eslint ."}}),
            "src/app.js": "export const a = 1;\n",
            "eslint.config.js": "export default [];\n",
            **_workflow("npx eslint --version", on="pull_request"),
        }
        with temp_project(files) as root:
            details = static_analysis.run(make_context(root)).details
        self.assertIn(self._inert("eslint"), [detail.removeprefix("JavaScript: ") for detail in details], details)


CXX = {"src/a.cpp": "int main() { return 0; }\n", ".clang-tidy": 'Checks: "bugprone-*"\n'}


class ClangTidyPrintsTests(unittest.TestCase):
    """clang-tidy's options that print its checks or its configuration analyse no file (upstream #782: EnergyPlus
    lists its checks in a set-up step)."""

    ANALYZERS = ("clang-tidy", "cppcheck")
    RUST: Mapping[str, str] = {
        "Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n",
        "src/lib.rs": "pub fn a() {}\n",
    }

    def _read(
        self, run: str, files: Mapping[str, str] = CXX, tools: tuple[str, ...] = ANALYZERS
    ) -> tuple[list[str], set[tuple[str, str]]]:
        """Which of `tools` `run` runs, and which it names without checking code, each with why."""
        with temp_project({**files, **_workflow(run)}) as root:
            facts = make_context(root).facts
        ran = [found.tool for found in facts.of(ToolRun) if found.tool in tools]
        return ran, {(found.tool, found.reason) for found in facts.of(InertRun) if found.tool in tools}

    def test_an_option_that_only_prints_is_no_run(self) -> None:
        for option, why in (
            ("list-checks", "it only lists its checks"),
            ("dump-config", "it only prints its configuration"),
            ("explain-config", "it only explains its configuration"),
            ("verify-config", "it only checks its configuration"),
        ):
            for dashes in ("--", "-"):
                with self.subTest(option=option, dashes=dashes):
                    read = self._read(f"clang-tidy {dashes}{option} -checks='-*,bugprone-*'")
                    self.assertEqual(read, ([], {("clang-tidy", why)}))

    def test_a_tool_named_with_its_version_is_the_tool(self) -> None:
        for name in ("clang-tidy-22", "/usr/lib/llvm-19/bin/clang-tidy-19", "C:/LLVM/bin/clang-tidy-19.exe"):
            with self.subTest(name=name):
                self.assertEqual(
                    self._read(f"{name} --list-checks"), ([], {("clang-tidy", "it only lists its checks")})
                )

    def test_a_run_on_a_file_is_a_run_under_either_name(self) -> None:
        for name in ("clang-tidy", "clang-tidy-22"):
            with self.subTest(name=name):
                self.assertEqual(self._read(f"{name} src/a.cpp"), (["clang-tidy"], set()))

    def test_a_subcommand_s_option_stays_its_own(self) -> None:
        """`cargo mutants --list` only lists; `cargo test --list` is another command."""
        tools = ("cargo-mutants", "cargo test")
        listed = self._read("cargo mutants --list", self.RUST, tools)
        self.assertEqual(listed, ([], {("cargo-mutants", "it only lists the mutants")}))
        self.assertEqual(self._read("cargo test --list", self.RUST, tools), (["cargo test"], set()))

    def test_the_option_is_another_program_s_own(self) -> None:
        """Only clang-tidy reads `--list-checks` so: the table names the program."""
        self.assertEqual(self._read("cppcheck --list-checks src"), (["cppcheck"], set()))

    def test_the_finding_says_clang_tidy_checks_nothing(self) -> None:
        with temp_project({**CXX, **_workflow("clang-tidy-22 --list-checks -checks='-*,bugprone-*'")}) as root:
            result = static_analysis.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("clang-tidy runs in CI but checks nothing (it only lists its checks)", result.details, result)


class PathsThatHoldNothingTests(unittest.TestCase):
    """A checker given only paths holding none of its languages' files checks nothing (upstream #476)."""

    def _runs(self, *lines: str) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        return self._runs_with({}, *lines)

    def _runs_with(self, extra: Mapping[str, str], *lines: str) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
        files = {**PYTHON, "scripts/run.sh": "echo hi\n", "LICENSE.md": "MIT\n", **extra, **_workflow(*lines)}
        with temp_project(files) as root:
            facts = make_context(root).facts
        return tuple(run.tool for run in facts.of(ToolRun)), tuple((run.tool, run.reason) for run in facts.of(InertRun))

    def test_a_repository_path_after_an_unlisted_program_s_option_leaves_its_reach_unknown(self) -> None:
        """#757: pylint's valued options are not listed, so `--verbose docs` may give `docs` to `--verbose` (all the
        code) or name it (none of it). Spelled `--opt=value`, or `.` either way, or after a listed program's flag, it
        is known."""
        files = {**PYTHON, "docs/b.md": "# b\n", **_workflow("pylint --verbose docs")}
        with temp_project(files) as root:
            [run] = make_context(root).facts.of(ToolRun)
        self.assertEqual(
            (run.tool, run.unread, run.paths), ("pylint", "`docs` or all its code: `--verbose` may take it", ())
        )
        # `src` or all the code: at least `src`, so code outside it is unknown, not missed.
        with temp_project({**files, "lib/b.py": "y = 1\n", **_workflow("pylint --verbose src")}) as root:
            [unbounded] = make_context(root).facts.of(ToolRun)
        self.assertEqual((unbounded.unread, unbounded.paths), ("`src` or all its code: `--verbose` may take it", ()))
        known_lines = (
            "pylint src",
            "pylint --rcfile=x.toml src",
            "pylint --verbose .",
            "ruff check --fix src",
            # Either way all the code: `src` holds it all.
            "pylint --verbose src",
        )
        for line in known_lines:
            with self.subTest(line=line), temp_project({**files, **_workflow(line)}) as root:
                [known] = make_context(root).facts.of(ToolRun)
                self.assertEqual(known.unread, "", line)
        # `.` is never an option's value, beside a path holding only part of the code too.
        with temp_project({**files, "lib/b.py": "y = 1\n", **_workflow("pylint --verbose . lib")}) as root:
            [whole] = make_context(root).facts.of(ToolRun)
        self.assertEqual(whole.unread, "")

    def test_a_doubted_word_beside_named_paths_adds_at_most_itself(self) -> None:
        """#757: beside paths named for sure, a doubted word is the option's value or one path more, never all the
        code: holding none of it, it changes nothing; holding some, that part is unknown."""
        files = {**PYTHON, "lib/b.py": "y = 1\n", "tools/c.py": "z = 1\n", ".pylintrc": "[MAIN]\n"}
        with temp_project({**files, **_workflow("pylint --rcfile .pylintrc src lib tools")}) as root:
            [sure] = make_context(root).facts.of(ToolRun)
        self.assertEqual((sure.unread, sure.paths), ("", ("src", "lib", "tools")))
        with temp_project({**files, **_workflow("pylint --verbose lib src")}) as root:
            [bounded] = make_context(root).facts.of(ToolRun)
        self.assertEqual(
            (bounded.unread, bounded.paths), ("`lib` or all its code: `--verbose` may take it", ("src", "lib"))
        )

    def test_a_bare_word_naming_nothing_is_no_path_of_a_tool_given_only_paths(self) -> None:
        """#757 (from #761): ruff, black and flake8 exit non-zero on a path that is not there; the repository shows
        it is not. A bare word that is there is a path like any other."""
        for line, tool in (("ruff check missing", "ruff check"), ("shellcheck missing", "shellcheck")):
            with self.subTest(line=line):
                runs, inert = self._runs(line)
                self.assertNotIn(tool, runs)
                self.assertIn((tool, "no file of the project's code is among the paths it names: missing"), inert)
        self.assertEqual(self._runs("ruff check src")[0], ("ruff check",))

    def test_paths_that_are_not_there_or_hold_no_file_of_its_languages_are_no_run(self) -> None:
        for line, tool, named in (
            ("ruff check nothing/", "ruff check", "nothing/"),
            ("shellcheck /dev/null", "shellcheck", "/dev/null"),
            ("ruff format --check missing.py", "ruff format", "missing.py"),
            ("ruff check LICENSE.md", "ruff check", "LICENSE.md"),
            # An option's value is judged when it has a suffix of the run's languages.
            ("mypy --config-file gone.py", "mypy", "gone.py"),
        ):
            with self.subTest(line=line):
                runs, inert = self._runs(line)
                self.assertEqual(runs, ())
                self.assertEqual(
                    inert, ((tool, f"no file of the project's code is among the paths it names: {named}"),)
                )

    def test_a_path_in_an_absolute_folder_is_outside_the_project_and_unjudged(self) -> None:
        """`cd /tmp/work` leaves the checkout: `tests/test_app.py` there is no project path (#858)."""
        self.assertEqual(self._runs("cd /tmp/work && pytest tests/test_app.py")[0], ("pytest",))

    def test_a_missing_path_in_a_folder_of_the_project_is_judged(self) -> None:
        """`src/gone` names a path in `src/`, which is there: no file of its (#858). For ruff, whose words are all
        paths, so does a bare `gone` (#757); for another tool it may be a task."""
        why = "no file of the project's code is among the paths it names: {}"
        for named in ("src/gone", "scripts/gone", "gone"):
            with self.subTest(named=named):
                self.assertEqual(self._runs(f"ruff check {named}"), ((), (("ruff check", why.format(named)),)))
        self.assertEqual(self._runs("mypy gone")[0], ("mypy",))
        self.assertEqual(self._runs("ruff check src/deep/gone")[0], ("ruff check",))

    def test_meson_s_source_folder_is_no_folder_the_job_writes(self) -> None:
        """After `meson setup build gen`, `gen/` is the source the build reads: a linter naming it checks nothing."""
        why = "no file of the project's code is among the paths it names: gen/"
        self.assertEqual(self._runs("meson setup build gen", "ruff check gen/")[1], (("ruff check", why),))
        self.assertEqual(self._runs("meson setup gen", "ruff check gen/")[0], ("ruff check",))

    def test_a_path_that_holds_its_files_beside_one_that_doesnt_is_a_run(self) -> None:
        self.assertEqual(self._runs("ruff check src nothing/")[0], ("ruff check",))
        self.assertEqual(self._runs('ruff check "$RUNNER_TEMP/a.py" src/')[0], ("ruff check",))
        # In a loop's folder, no path is judged, but what a variable lists is read.
        loop = 'for d in a b; do (cd "$d" && ruff check src {}); done'
        self.assertEqual(self._runs(loop.format('"$RUNNER_TEMP/b.py"'))[0], ("ruff check",))
        with temp_project({**PYTHON, **_workflow(loop.format("$FILES"))}) as root:
            [run] = make_context(root).facts.of(ToolRun)
        self.assertEqual(run.unread, "`$FILES`")
        # An address is no path of the project.
        self.assertEqual(self._runs("ruff check https://example.com/a.py")[0], ("ruff check",))

    def test_a_flag_before_the_path_does_not_hide_it(self) -> None:
        """Only valued options (inert_commands.toml) take the next word; after a flag it is a path (upstream #574)."""
        files = {"src/m.f90": "module m\nend module m\n"}
        for line, tool, named in (
            ("shfmt -d /dev/null", "shfmt", "/dev/null"),
            ("shellcheck -x /dev/null", "shellcheck", "/dev/null"),
            ("fprettify -r empty/", "fprettify", "empty/"),
            ("ruff check --fix nothing/", "ruff check", "nothing/"),
            ("mypy --strict nothing/", "mypy", "nothing/"),
            ("ruff check --select E nothing/", "ruff check", "nothing/"),
        ):
            with self.subTest(line=line):
                runs, inert = self._runs_with(files, line)
                self.assertNotIn(tool, runs)
                self.assertIn((tool, f"no file of the project's code is among the paths it names: {named}"), inert)

    def test_a_valued_option_keeps_its_value(self) -> None:
        self.assertEqual(self._runs("ruff check --select E")[0], ("ruff check",))
        self.assertEqual(self._runs("mypy --config-file setup.cfg")[0], ("mypy",))
        self.assertEqual(self._runs("shellcheck -s bash scripts/run.sh")[0], ("shellcheck",))
        # A prefix of a valued option is that option where the parser takes prefixes (mypy), else a flag (pytest).
        self.assertEqual(self._runs("mypy --config ./mypy.ini")[0], ("mypy",))
        self.assertEqual(self._runs("shellcheck --sev style scripts/run.sh")[0], ("shellcheck",))
        self.assertEqual(
            self._runs("ruff check --conf ruff.toml")[1],
            (("ruff check", "no file of the project's code is among the paths it names: ruff.toml"),),
        )

    def test_a_glob_s_braces_are_its_alternatives(self) -> None:
        """`src/*.{py,pyi}` matches `src/app.py`, as prettier's and the shell's globs do (#714)."""
        self.assertEqual(self._runs("ruff check 'src/*.{pyi,py}'")[0], ("ruff check",))

    def test_a_globstar_and_a_go_package_pattern_name_what_they_match(self) -> None:
        """`**/` matches no folder too (`src/**/*.py` matches `src/app.py`); Go's `./...` is the folder and below."""
        self.assertEqual(self._runs("ruff check 'src/**/*.py'")[0], ("ruff check",))
        files = {
            "go.mod": "module shop\n",
            "main.go": "package main\n",
            **_workflow("go vet ./...", "go vet ./cmd/..."),
        }
        files["cmd/shop/main.go"] = "package main\n"
        with temp_project(files) as root:
            self.assertEqual([run.tool for run in make_context(root).facts.of(ToolRun)], ["go vet", "go vet"])

    def test_paths_of_a_language_no_source_file_records_are_not_judged(self) -> None:
        """Markdown docs are found by the docs site's probe, not as source files: what holds them is not known."""
        files = {
            "mkdocs.yml": "site_name: Shop\n",
            "docs/index.md": "# Shop\n",
            **_workflow("markdownlint 'docs/**/*.md'"),
        }
        with temp_project(files) as root:
            self.assertEqual(make_context(root).facts.of(InertRun), ())

    def test_an_option_s_value_and_a_bare_word_are_not_taken_for_paths(self) -> None:
        self.assertEqual(self._runs("ruff check --output-file reports/out.txt")[0], ("ruff check",))
        self.assertEqual(self._runs("mypy app")[0], ("mypy",))

    def test_a_test_run_s_paths_are_judged_by_what_an_earlier_step_makes(self) -> None:
        """A test run given a folder an earlier step of its job makes is a run (upstream #476)."""
        self.assertEqual(self._runs("mkdir -p build/tests", "pytest build/tests")[0], ("pytest",))
        self.assertEqual(self._runs("pytest build/tests")[0], ())

    def test_a_step_makes_the_paths_its_words_and_option_values_name_where_it_runs(self) -> None:
        """Not an option itself, a lone option letter, or a value that is not one path (#856)."""
        for lines, ran in (
            (("cd sub && mkdir -p gen/t && pytest gen/t",), True),
            (("cd sub && tool -B && pytest gone/t",), False),
            (("tool --into=gen/t", "pytest gen/t"), True),
            (("tool --define=out=gen/t", "pytest gen/t"), False),
            (("tool --gen/t", "pytest gen/t"), False),
        ):
            with self.subTest(lines=lines):
                self.assertEqual(self._runs(*lines)[0] == ("pytest",), ran)


_MADE = "no path it names is in the repository or made by an earlier step of its job"


class BuildTreesOutsideTests(unittest.TestCase):
    def test_a_configure_outside_the_project_makes_a_tree_only_from_the_checkout(self) -> None:
        """Upstream #770: `cd /srv/build && cmake "$GITHUB_WORKSPACE"` builds the project there."""
        for line, trees in (
            ('cmake "$GITHUB_WORKSPACE"', ["/srv/build"]),
            ('cmake -S "$GITHUB_WORKSPACE"', ["/srv/build"]),
            ('cmake "$GITHUB_WORKSPACE" -B out', ["/srv/build/out"]),
            # A bare `-B`, which cmake rejects, names no tree: it builds where it runs.
            ('cmake "$GITHUB_WORKSPACE" -B', ["/srv/build"]),
            ("cmake ..", []),
        ):
            with self.subTest(line=line):
                self.assertEqual(list(build_trees(dataclasses.replace(command(line), directory="/srv/build"))), trees)


class TestPathsNothingMakesTests(unittest.TestCase):
    """A test run given only paths neither in the repository nor made earlier checks nothing (upstream #476).

    One given paths whose existence can't be known is unknown.
    """

    TESTS: Mapping[str, str] = {"tests/test_app.py": "def test_x():\n    pass\n"}

    def _facts(self, *lines: str, files: Mapping[str, str] | None = None) -> Facts:
        project = {**PYTHON, **self.TESTS, **(files or {}), **_workflow(*lines)}
        with temp_project(project) as root:
            return make_context(root).facts

    def _runs(self, *lines: str, files: Mapping[str, str] | None = None) -> tuple[str, ...]:
        return tuple(run.tool for run in self._facts(*lines, files=files).of(ToolRun))

    def _inert(self, *lines: str, files: Mapping[str, str] | None = None) -> tuple[tuple[str, str], ...]:
        return tuple((run.tool, run.reason) for run in self._facts(*lines, files=files).of(InertRun))

    def test_what_a_test_run_s_path_is_judged_by(self) -> None:
        """Only a project path is judged: not a variable, a variable folder, a URL or a path outside the checkout.
        Go's `./...` is the folder it runs in (#858)."""
        go = {"go.mod": "module example.com/x\n", "a.go": "package x\n", "a_test.go": "package x\n"}
        sub = {**go, "sub/go.mod": "module example.com/s\n", "sub/b_test.go": "package s\n"}
        for line, files, runs in (
            ('pytest "$TESTS"', None, ("pytest",)),
            ('cd "$DIR" && pytest tests/gone.py', None, ("pytest",)),
            ("pytest http://example.com/t.py", None, ("pytest",)),
            ("cd /srv/work && pytest tests/gone.py", None, ("pytest",)),
            ("pytest tests/", None, ("pytest",)),
            ("pytest tests/test_app.py::test_x", None, ("pytest",)),
            ("pytest tests/gone", None, ()),
            ("go test ./...", go, ("go test",)),
            ("cd sub && go test ./...", sub, ("go test",)),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._runs(line, files=files), runs)

    def test_a_folder_below_or_outside_the_checkout_reaches_its_files_or_none(self) -> None:
        """`tests/...` is `tests/` and the folders below it, which hold its files; in a step's absolute
        `working-directory`, `tests/gone.py` is outside the checkout, so not judged."""
        for step in (
            {"run": "pytest tests/gone.py", "working-directory": "/srv/work"},
            {"run": "pytest ./... tests/gone.py"},
            {"run": "pytest tests/... tests/gone.py"},
        ):
            workflow = json.dumps({"jobs": {"t": {"runs-on": "ubuntu-latest", "steps": [step]}}})
            with self.subTest(step=step), temp_project({**PYTHON, **self.TESTS, GITHUB_WORKFLOW: workflow}) as root:
                self.assertEqual([run.tool for run in make_context(root).facts.of(ToolRun)], ["pytest"])

    def test_paths_nothing_makes_are_no_run(self) -> None:
        for line, named in (
            ("pytest build/tests", "build/tests"),
            ("pytest missing_test.py", "missing_test.py"),
            ("pytest /dev/null", "/dev/null"),
            ("pytest nothing/ gone/test_x.py", "nothing/, gone/test_x.py"),
            # A flag before the path does not hide it (upstream #574).
            ("pytest --cov-branch gone/", "gone/"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._inert(line), (("pytest", f"{_MADE}: {named}"),))

    def test_a_coverage_plugin_or_launcher_on_a_run_that_checks_nothing_earns_nothing(self) -> None:
        """pytest-cov and launchers (`python -m`, `uv run`) check what the runner they run is given (upstream #575)."""
        for line, tools in (
            ("pytest --cov --cov-branch --cov-fail-under=80 gone/", ("pytest-cov", "pytest")),
            ("python -m pytest gone/", ("pytest",)),
            ("coverage run --branch -m pytest gone/", ("coverage.py", "pytest")),
            ("python -m coverage run --branch -m pytest gone/", ("coverage.py", "pytest")),
            ("uv run pytest gone/", ("pytest",)),
            ("poetry run pytest --cov --cov-branch gone/", ("pytest-cov", "pytest")),
            ("uv run coverage run --branch -m pytest gone/", ("coverage.py", "pytest")),
        ):
            project = {**PYTHON, "tests/test_app.py": "def test_x():\n    pass\n", **_workflow(line)}
            with self.subTest(line=line), temp_project(project) as root:
                context = make_context(root)
                self.assertEqual(context.facts.of(ToolRun), ())
                inert = {(run.tool, run.reason) for run in context.facts.of(InertRun)}
                self.assertEqual(inert, {(tool, f"{_MADE}: gone/") for tool in tools})
                # Each check the line would earn says why it earns nothing.
                for check in (tests_run, coverage) if len(tools) > 1 else (tests_run,):
                    result = check.run(context)
                    self.assertNotEqual(result.status, Status.PASS, result)
                    self.assertTrue(any("gone/" in detail for detail in result.details), result)

    def test_a_launched_runner_given_a_path_of_the_repository_runs(self) -> None:
        for line, tools in (
            ("python -m pytest tests/", ("pytest",)),
            ("coverage run --branch -m pytest tests/", ("coverage.py", "pytest")),
            ("python3 -m coverage run --branch -m pytest tests/", ("coverage.py", "pytest")),
            ("uv run pytest tests/", ("pytest",)),
            # A script given to `python` is no launcher: its arguments are its own.
            ("python run_tests.py -m gone/", ()),
        ):
            with self.subTest(line=line):
                self.assertEqual(sorted(self._runs(line)), sorted(tools))

    def test_a_path_of_the_repository_is_a_run(self) -> None:
        for line in ("pytest tests", "pytest tests/test_app.py::test_x", "pytest 'tests/*.py'", "pytest . -k x"):
            with self.subTest(line=line):
                self.assertEqual(self._runs(line), ("pytest",))
        self.assertEqual(self._runs("pytest tests nothing/"), ("pytest",))

    def test_a_path_an_earlier_step_makes_is_a_run(self) -> None:
        compound = ("{ echo x; } > build", "if true; then echo x; fi > build", "while false; do :; done >> build")
        wrapped = ("echo x | sudo tee build", "ls | xargs touch build")
        made_by = ("mkdir -p build", "mkdir -pbuild", "touch build/tests", "echo x > build", "cp -r tests build")
        for made in (*made_by, *compound, *wrapped):
            with self.subTest(made=made):
                self.assertEqual(self._runs(made, "pytest build/tests"), ("pytest",))
        self.assertEqual(self._runs("mkdir -p build/tests/unit", "pytest build/tests"), ("pytest",))

    def test_a_file_a_wrapped_writer_makes_is_the_job_s_not_the_project_s(self) -> None:
        """`sudo tee` and `xargs touch` write as `tee` and `touch` do: a run on what they wrote covers none of the
        project (#856)."""
        for made in ("echo x | tee gen.py", "echo x | sudo tee gen.py", "ls | xargs touch gen.py", "echo x > gen.py"):
            with self.subTest(made=made):
                with temp_project({**PYTHON, **_workflow(made, "ruff check gen.py")}) as root:
                    runs = make_context(root).facts.of(ToolRun)
                self.assertEqual([(run.tool, run.scope) for run in runs], [("ruff check", ())])

    def test_a_build_tree_a_configure_names_is_made(self) -> None:
        """A build makes folders, not source files, but anything may be in the tree a configure makes."""
        for made in ("cmake -B build", "cmake -S . -Bbuild", "meson setup build"):
            with self.subTest(made=made):
                self.assertEqual(self._runs(made, "pytest build/test_gen.py"), ("pytest",))
        # A tree is named from where the configure runs.
        self.assertEqual(self._runs("cd sub && cmake -B build", "pytest sub/build/test_gen.py"), ("pytest",))
        # meson's source folder, after the build tree, is no tree.
        self.assertEqual(self._runs("meson setup build src", "pytest src/test_gen.py"), ())

    def test_a_configure_names_no_other_build_tree(self) -> None:
        """Another folder, a bare `-B` or none names no build tree."""
        for made in ("cmake -B other", "cmake -B", "meson setup", "meson setup --wipe"):
            with self.subTest(made=made):
                self.assertEqual(self._runs(made, "pytest build/test_gen.py"), ())

    def test_a_test_run_makes_no_path(self) -> None:
        """#773: a test runner is no build, so a path no step makes stays missing after it."""
        for earlier in ("ctest --test-dir build", "npm test"):
            with self.subTest(earlier=earlier):
                self.assertEqual(self._runs(earlier, "pytest gone/"), ())

    def test_a_path_made_only_later_is_not_there_when_it_runs(self) -> None:
        self.assertEqual(self._runs("pytest build/tests", "mkdir -p build"), ())

    def test_after_a_build_any_path_may_be_made_but_what_builds_read(self) -> None:
        """A build may write unnamed outputs (`make` writes `./test`), but not a source or build file."""
        self.assertEqual(self._runs("make", "pytest gone/tests"), ("pytest",))
        self.assertEqual(self._runs("pip install .", "pytest build/tests"), ("pytest",))
        self.assertEqual(self._runs("make", "pytest gone/test_x.py"), ())
        self.assertEqual(self._runs("make", "pytest gone/pyproject.toml"), ())
        self.assertEqual(self._runs("echo hi", "pytest gone/tests"), ())

    def test_words_that_are_no_paths_are_not_judged(self) -> None:
        for line in ("pytest -k test_x", "pytest --junitxml=out/report.xml", "pytest -p no:cacheprovider", "pytest x"):
            with self.subTest(line=line):
                self.assertEqual(self._runs(line), ("pytest",))
        self.assertEqual(self._runs("pytest /usr/share/tests"), ("pytest",))
        self.assertEqual(self._runs("pytest '[],'"), ("pytest",))
        self.assertEqual(self._runs("pytest ../shared/tests"), ("pytest",))

    def test_without_the_repository_s_files_no_path_is_judged(self) -> None:
        """Facts made without the repository's files (`facts.repository.RepositoryFiles`) say nothing of a path."""
        facts = self._facts("pytest build/tests")
        kept = Facts(fact for fact in facts if not isinstance(fact, RepositoryFiles))
        runs = [found for found in tool_runs(kept, known_tools()) if isinstance(found, ToolRun)]
        self.assertEqual([run.tool for run in runs if run.tool == "pytest"], ["pytest"])

    def test_a_glob_no_file_of_the_repository_matches_is_unknown(self) -> None:
        facts = self._facts("pytest 'gen/*_test.py' 'more/*_test.py'")
        self.assertEqual((facts.of(ToolRun), facts.of(InertRun)), ((), ()))
        [run] = facts.of(Command)
        reason = "whether a path it names is there when it runs is not known: gen/*_test.py, more/*_test.py"
        expected = Unknown(
            origin=run.origin, subject="the pytest run", reason=reason, hides="settings", tools=("pytest",)
        )
        self.assertEqual([found for found in facts.of(Unknown) if found.subject == "the pytest run"], [expected])

    def test_a_variable_is_not_judged(self) -> None:
        """A run given only variables is neither inert nor unknown; a literal path beside them is judged (#476)."""
        for line in ('pytest "$@"', "pytest $TESTS", 'pytest "$DIR"'):
            with self.subTest(line=line):
                facts = self._facts(line)
                self.assertEqual([run.tool for run in facts.of(ToolRun)], ["pytest"])
                self.assertFalse([found for found in facts.of(Unknown) if found.subject == "the pytest run"])
        self.assertEqual(self._inert("pytest $TESTS gone/tests"), (("pytest", f"{_MADE}: gone/tests"),))
        self.assertEqual(self._runs("pytest $TESTS tests"), ("pytest",))

    def test_a_coverage_tool_s_report_directory_is_what_it_makes(self) -> None:
        """kcov writes its report directory and runs the path after it (upstream #476)."""
        files = {"scripts/run.sh": "echo hi\n", "test/a.bats": "@test 'x' { true; }\n"}
        self.assertIn("kcov", self._runs("kcov out/ scripts/run.sh", files=files))
        self.assertIn("kcov", self._runs("kcov out/ bats test", files=files))
        for line in ("kcov out/ build/run_tests", "kcov out/ build/run_tests test"):
            with self.subTest(line=line):
                self.assertIn(("kcov", f"{_MADE}: build/run_tests"), self._inert(line, files=files))
        # Only the word after the report directory is read: what follows is the command's.
        self.assertEqual(self._inert("kcov out/ scripts/run.sh gone/args", files=files), ())
        self.assertEqual(
            self._inert("kcov out/ gone/run scripts/run.sh", files=files), (("kcov", f"{_MADE}: gone/run"),)
        )

    def test_the_finding_says_why(self) -> None:
        with temp_project({**PYTHON, **_workflow("pytest build/tests")}) as root:
            result = tests_run.run(make_context(root))
        self.assertIn(f"pytest runs in CI but checks nothing ({_MADE}: build/tests)", said(result), result)


class WordsThatRunNothingTests(unittest.TestCase):
    """A command that only prints (`echo gitleaks`) names tools without running them (upstream #476)."""

    def _check(self, check: Check, line: str) -> Result:
        with temp_project({**PYTHON, **_workflow(line)}) as root:
            return check.run(make_context(root))

    def test_a_tool_named_in_what_a_command_prints_is_not_run(self) -> None:
        for line in ("echo gitleaks actionlint jscpd", "printf 'npx jscpd .'", ": jscpd", "true jscpd"):
            with self.subTest(line=line):
                self.assertEqual(self._check(copy_paste_detection, line).status, Status.FAIL)

    def test_a_tool_claimed_by_the_text_of_a_command_that_prints_is_not_run(self) -> None:
        """Emacs Lisp lints are claimed by command text (`eask lint package`), which an echo also holds."""
        files = {"foo.el": ";;; foo.el --- x\n(provide 'foo)\n", "Eask": '(package "foo" "0.1" "x")\n'}
        with temp_project({**files, **_workflow('echo "eask lint package; eask lint checkdoc"')}) as root:
            self.assertEqual(make_context(root).facts.of(ToolRun), ())

    def test_a_tool_a_command_runs_is_found(self) -> None:
        self.assertEqual(self._check(copy_paste_detection, "npx jscpd --threshold 5 .").status, Status.PASS)


_POM = "<project><modelVersion>4.0.0</modelVersion><artifactId>shop</artifactId>{parent}{build}</project>\n"
_JAVA = {"src/main/java/shop/Shop.java": "package shop; class Shop {}\n"}


def _pom(*plugins: str, parent: str = "") -> dict[str, str]:
    declared = "".join(f"<plugin><artifactId>{plugin}</artifactId></plugin>" for plugin in plugins)
    build = f"<build><plugins>{declared}</plugins></build>" if plugins else ""
    return {"pom.xml": _POM.format(parent=parent, build=build), **_JAVA}


class UndeclaredPluginTests(unittest.TestCase):
    """A Maven prefix goal (`jacoco:report`) runs only if the POM declares its plugin or Maven owns it (#476)."""

    _GOALS = "mvn -B verify jacoco:report pitest:mutationCoverage dependency-check:check spotbugs:check"

    def _facts(self, files: dict[str, str], line: str = _GOALS) -> tuple[set[str], set[tuple[str, str]]]:
        with temp_project({**files, **_workflow(line)}) as root:
            facts = make_context(root).facts
        return {run.tool for run in facts.of(ToolRun)}, {(run.tool, run.reason) for run in facts.of(InertRun)}

    def test_a_goal_of_a_plugin_no_pom_declares_is_no_run(self) -> None:
        runs, inert = self._facts(_pom())
        self.assertEqual(runs & {"JaCoCo", "PIT", "OWASP dependency-check", "SpotBugs"}, set())
        why = "no POM declares jacoco-maven-plugin, so Maven finds no plugin for jacoco:report"
        self.assertIn(("JaCoCo", why), inert)

    def test_a_declared_plugin_a_full_name_or_one_of_maven_s_own_is_run(self) -> None:
        declared = _pom("jacoco-maven-plugin", "pitest-maven", "dependency-check-maven", "spotbugs-maven-plugin")
        self.assertLessEqual({"JaCoCo", "PIT", "OWASP dependency-check", "SpotBugs"}, self._facts(declared)[0])
        full = "mvn verify org.jacoco:jacoco-maven-plugin:0.8.12:report"
        self.assertIn("JaCoCo", self._facts(_pom(), full)[0])
        self.assertIn("PMD", self._facts(_pom(), "mvn verify pmd:check")[0])

    def test_a_parent_from_outside_the_repository_may_declare_it(self) -> None:
        parent = "<parent><groupId>org.example</groupId><artifactId>corp-parent</artifactId></parent>"
        self.assertIn("JaCoCo", self._facts(_pom(parent=parent))[0])


_MIX = (
    "defmodule Shop.MixProject do\n  use Mix.Project\n  def project, do: [app: :shop, deps: deps()]\n"
    "  defp deps do\n    [{deps}]\n  end\nend\n"
)
_ELIXIR = {"lib/shop.ex": "defmodule Shop do\nend\n"}


class UndeclaredMixPackageTests(unittest.TestCase):
    """A Mix task of a package neither depended on nor installed as an archive isn't there (upstream #476)."""

    _TASKS = "mix sobelow --exit && mix deps.audit && mix credo --strict && mix coveralls"
    _TOOLS = frozenset({"Sobelow", "mix_audit", "Credo", "excoveralls"})

    def _runs(self, deps: str, *lines: str, files: Mapping[str, str] | None = None) -> set[str]:
        project = {"mix.exs": _MIX.replace("{deps}", deps), **_ELIXIR, **(files or _workflow(*lines))}
        with temp_project(project) as root:
            return {run.tool for run in make_context(root).facts.of(ToolRun)}

    def test_a_task_of_a_package_mix_exs_doesn_t_list_is_no_run(self) -> None:
        self.assertEqual(self._runs("", self._TASKS) & self._TOOLS, set())

    def test_a_listed_package_or_an_installed_archive_runs(self) -> None:
        deps = (
            '{:credo, "~> 1.7", only: [:dev, :test], runtime: false}, {:sobelow, "~> 0.13"}, '
            '{:mix_audit, "~> 2.1"}, {:excoveralls, "~> 0.18"}'
        )
        self.assertEqual(self._runs(deps, self._TASKS) & self._TOOLS, self._TOOLS)
        self.assertIn("Sobelow", self._runs("", "mix archive.install hex sobelow --force", "mix sobelow --exit"))

    def test_hex_audit_and_the_sobelow_action_need_nothing_listed(self) -> None:
        self.assertIn("mix_audit", self._runs("", "mix hex.audit"))
        action = {
            GITHUB_WORKFLOW: json.dumps(
                {"jobs": {"s": {"runs-on": "ubuntu-latest", "steps": [{"uses": "sobelow/action@v1"}]}}}
            )
        }
        self.assertIn("Sobelow", self._runs("", files=action))


class ForeignSourcesTests(unittest.TestCase):
    """A run naming only source files its job wrote reaches no project code; one also naming a project file, in the
    folder it runs in, does (#858)."""

    CPP: Mapping[str, str] = {
        "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nadd_executable(app main.cpp)\n",
        "main.cpp": "int main() {}\n",
        "sub/lib.cpp": "int f() { return 0; }\n",
    }

    def _scope(self, *steps: Mapping[str, str]) -> list[tuple[str, ...]]:
        workflow = json.dumps({"jobs": {"t": {"runs-on": "ubuntu-latest", "steps": list(steps)}}})
        with temp_project({**self.CPP, GITHUB_WORKFLOW: workflow}) as root:
            return [run.scope for run in make_context(root).facts.of(ToolRun) if run.tool == "clang-tidy"]

    def test_only_written_sources_reach_nothing(self) -> None:
        write = {"run": "echo 'int x;' > gen.cpp"}
        self.assertEqual(self._scope(write, {"run": "clang-tidy gen.cpp"}), [()])
        self.assertEqual(self._scope(write, {"run": "clang-tidy gen.cpp -Dx.cpp"}), [()])
        self.assertEqual(self._scope(write, {"run": "clang-tidy main.cpp gen.cpp"}), [(".",)])

    def test_a_project_file_the_job_overwrites_is_found_in_the_folder_it_runs_in(self) -> None:
        write = {"run": "echo 'int x;' > lib.cpp", "working-directory": "sub"}
        self.assertEqual(self._scope(write, {"run": "clang-tidy lib.cpp", "working-directory": "sub"}), [("sub",)])


if __name__ == "__main__":
    unittest.main()
