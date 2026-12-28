from __future__ import annotations

import json
import unittest
from dataclasses import replace

from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.python.analysis import ruff_check
from project_validator.ecosystems.ruby.practices import RUBY_LINTER
from project_validator.ecosystems.rust import RUST
from project_validator.ecosystems.rust.lints import package_reach
from project_validator.facts import Facts, Origin
from project_validator.facts.analysis import ANALYSIS, CHECKS, TYPE_CHECK, Strictness
from project_validator.facts.build import BuildTarget
from project_validator.facts.scopes import Reached
from project_validator.facts.tools import CORRECTS, Run, _agreed, known_tools
from project_validator.policy.analysis import judge_analysis, judge_type_checking
from project_validator.questions import Answer, runs_of
from project_validator.questions.tooling import aspect_answers, tool_answer
from project_validator.views.common import _language_reach
from tests.support import (
    BARE_PROJECT,
    GITHUB_WORKFLOW,
    WELL_CONFIGURED,
    WELL_CONFIGURED_GO,
    WELL_CONFIGURED_PYTHON,
    WELL_CONFIGURED_RUST,
    checked_with_steps,
    dotnet_projects,
    github_job,
    make_context,
    run_as,
    run_check,
    run_in_every_layout,
    temp_project,
)
from tests.support import command as ci_command
from tests.test_uncompiled import _demo

C_HINT = (
    "consider running clang-tidy (CMAKE_CXX_CLANG_TIDY, checks chosen in a .clang-tidy), cppcheck "
    "--error-exitcode=1 (CMAKE_CXX_CPPCHECK) or scan-build --status-bugs (the Clang Static Analyzer) in CI"
)
PYTHON_HINT = "consider running ruff check, pylint or flake8 in CI"
RUST_HINT = "consider running cargo clippy in CI"
DEFAULTS = "{} has no configuration of its checks, so it runs only its defaults"
CLANG_TIDY_CONFIG = {".clang-tidy": "Checks: 'bugprone-*'\n"}
GOLANGCI_CI = github_job("ubuntu-latest", "golangci-lint run ./...")
CONFIGURES = github_job("ubuntu-latest", "cmake -S . -B build")
BOTH_ANALYZERS = "set(CMAKE_CXX_CLANG_TIDY clang-tidy)\nset(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n"


class StaticAnalysisTests(unittest.TestCase):
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertLessEqual(C_FAMILY | {"Python", "Rust", "Go"}, static_analysis.languages)

    def test_well_configured_projects_pass(self) -> None:
        cases = (
            (WELL_CONFIGURED, (CXX,), "clang-tidy (.clang-tidy) and cppcheck run"),
            (WELL_CONFIGURED_PYTHON, (PYTHON,), "ruff check runs"),
            (
                WELL_CONFIGURED_RUST,
                (RUST,),
                "the root: clippy (Cargo.toml) runs; fuzz (tests only): clippy (fuzz/Cargo.toml) runs",
            ),
            (WELL_CONFIGURED_GO, (GO,), "go vet, staticcheck and golangci-lint (.golangci.yml) run"),
        )
        for files, ecosystems, message in cases:
            with self.subTest(message):
                self.assertEqual(run_as(self, static_analysis, files, *ecosystems), Result.passed(message))


class CAndCxxTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, static_analysis, files)

    def test_fails_when_no_analyzer_runs(self) -> None:
        self.assertEqual(self._run(BARE_PROJECT), Result.failed("no static analyzer runs", C_HINT))

    def test_either_analyzer_alone_passes(self) -> None:
        result = self._run({**CLANG_TIDY_CONFIG, **github_job("ubuntu-latest", "run-clang-tidy -p build")})
        self.assertEqual(result, Result.passed("clang-tidy (.clang-tidy) runs"))
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n", **CONFIGURES}
        self.assertEqual(self._run(cmake), Result.passed("cppcheck runs"))

    def test_a_configured_analyzer_that_does_not_run_beside_one_that_does_passes(self) -> None:
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n", **CONFIGURES}
        self.assertEqual(self._run({**CLANG_TIDY_CONFIG, **cmake}), Result.passed("cppcheck runs"))

    def test_fails_when_only_a_configuration_exists(self) -> None:
        expected = Result.failed("clang-tidy is configured (.clang-tidy) but does not run", C_HINT)
        self.assertEqual(self._run(CLANG_TIDY_CONFIG), expected)

    def test_a_cmake_variable_runs_an_analyzer_only_where_ci_configures_the_build(self) -> None:
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n"}
        self.assertEqual(self._run(cmake), Result.failed("no static analyzer runs", C_HINT))
        on_the_command_line = github_job(
            "ubuntu-latest", "cmake -S . -B b -DCMAKE_CXX_CLANG_TIDY=clang-tidy && cppcheck --error-exitcode=1 ."
        )
        self.assertEqual(self._run({**CLANG_TIDY_CONFIG, **on_the_command_line}).status, Status.PASS)

    def test_warns_when_clang_tidy_runs_without_a_configuration(self) -> None:
        files = {
            "CMakeLists.txt": BOTH_ANALYZERS,
            **CONFIGURES,
        }
        expected = Result.warned(
            f"clang-tidy and cppcheck run, but {DEFAULTS.format('clang-tidy')}", C_HINT, cause="core-only"
        )
        self.assertEqual(self._run(files), expected)

    def test_a_rest_warning_beside_a_command_not_read_is_unknown(self) -> None:
        """The command may define its checks (docs/rules.md section 1, rule 2)."""
        files = {
            "CMakeLists.txt": BOTH_ANALYZERS,
            **github_job("ubuntu-latest", "cmake -S . -B build && ${{ inputs.more }}"),
        }
        result = self._run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(
            result.message.startswith("clang-tidy and cppcheck run, but whether its rest is in place is unknown")
        )
        allowed = run_in_every_layout(self, static_analysis, files, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.WARN)

    def test_an_analyzer_target_property_reaches_only_the_files_of_its_targets(self) -> None:
        """uber/h3 sets C_CLANG_TIDY on its library only: its apps and tests are not analysed, and their lines are
        absent (#938)."""
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nadd_library(core core.cpp)\n"
            "add_executable(app main.cpp)\nset_target_properties({} PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        files = {"core.cpp": "int f() { return 1; }\n", "main.cpp": "int main() {}\n", **CLANG_TIDY_CONFIG}
        cases = (
            ("core", "clang-tidy (.clang-tidy) runs, but not on all the code", (((), 0.5), (("absent",), 0.5))),
            ("core app", "clang-tidy (.clang-tidy) runs", (((), 1.0),)),
        )
        for targets, message, lines in cases:
            with self.subTest(targets):
                project = {**files, "CMakeLists.txt": cmake.format(targets)}
                result = checked_with_steps(static_analysis, project, "cmake -S . -B build")
                self.assertIn(f"C++: {message}", result.message)
                [cxx] = (place for place in result.places if place.ecosystem == "C++")
                self.assertEqual(cxx.result.histogram, lines)

    def test_an_analyzer_on_some_targets_runs_there(self) -> None:
        """It runs, on part of the code (#938): no tool idle, in product or auxiliary code."""
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e CXX)\nadd_library(one one.cpp)\n"
            "add_executable(two two.cpp)\nset_target_properties(one PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        for folder, auxiliary in (("src", ()), ("examples", ("example",))):
            with self.subTest(folder=folder):
                sources = {f"{folder}/one.cpp": "int f();\n", f"{folder}/two.cpp": "int main() {}\n"}
                configures = github_job("ubuntu-latest", f"cd {folder} && cmake -S . -B build")
                project = {f"{folder}/CMakeLists.txt": cmake, **sources, **CLANG_TIDY_CONFIG, **configures}
                with temp_project(project) as root:
                    facts = make_context(root, auxiliary=auxiliary).facts
                [answer] = aspect_answers(ANALYSIS, CHECKS)("C++", facts).units
                self.assertEqual((answer.answer, answer.unapplied), (Answer.YES, ()))

    def test_the_folders_shown_reached_are_those_its_targets_compile(self) -> None:
        """The view reads the runs as the check does (#938): b/ compiles only into `two`, which runs no clang-tidy."""
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e CXX)\nadd_library(one a/one.cpp)\n"
            "add_executable(two b/two.cpp)\nset_target_properties(one PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        sources = {"a/one.cpp": "int f();\n", "b/two.cpp": "int main() {}\n"}
        configures = github_job("ubuntu-latest", "cmake -S . -B build")
        with temp_project({"CMakeLists.txt": cmake, **sources, **CLANG_TIDY_CONFIG, **configures}) as root:
            facts = make_context(root).facts
        self.assertEqual(_language_reach("C++", ".", facts), "a/ (1 line): clang-tidy; b/ (1 line): not clang-tidy")

    def test_a_file_one_target_running_it_compiles_is_analysed(self) -> None:
        """shared.cpp is compiled by `lib`, which runs clang-tidy, and `app`, which does not: only two.cpp is unset."""
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e CXX)\nadd_library(lib one.cpp shared.cpp)\n"
            "add_executable(app two.cpp shared.cpp)\nset_target_properties(lib PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        sources = {"one.cpp": "", "two.cpp": "int main() {}\n", "shared.cpp": ""}
        with temp_project({"CMakeLists.txt": cmake, **sources, **CLANG_TIDY_CONFIG, **CONFIGURES}) as root:
            facts = make_context(root).facts
        self.assertEqual(
            [(run.tool, run.unset) for run in runs_of(ANALYSIS, "C++", ".", facts)], [("clang-tidy", {"two.cpp"})]
        )

    def test_an_analyzer_on_none_of_the_targets_here_is_named(self) -> None:
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e C CXX)\nadd_library(one one.cpp)\n"
            "add_library(c c.c)\nset_target_properties(c PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        with temp_project(
            {"CMakeLists.txt": cmake, "one.cpp": "", "c.c": "", **CLANG_TIDY_CONFIG, **CONFIGURES}
        ) as root:
            facts = make_context(root).facts
        [answer] = aspect_answers(ANALYSIS, CHECKS)("C++", facts).units
        self.assertEqual(
            judge_analysis(answer, allow_unknown=False).message,
            "the build runs clang-tidy on none of the targets compiling the C++ files here",
        )

    def test_a_required_analyzer_ci_does_not_run_is_named(self) -> None:
        files = {
            **CLANG_TIDY_CONFIG,
            **github_job("ubuntu-latest", "clang-tidy -p build src/a.cpp"),
            "src/a.cpp": "int f();\n",
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        tools = tuple(
            replace(tool, required=frozenset({ANALYSIS})) if tool.name == "cppcheck" else tool for tool in known_tools()
        )
        answer = tool_answer(ANALYSIS, CHECKS, "C++", facts, tools)
        self.assertEqual(
            judge_analysis(answer, allow_unknown=False).message,
            "clang-tidy (.clang-tidy) runs, but cppcheck does not run",
        )

    def test_past_four_folders_the_rest_are_counted(self) -> None:
        files = {f"{folder}/m.py": "x = 1\n" for folder in "abcde"}
        with temp_project(
            {**files, "pyproject.toml": "[project]\nname = 'a'\n", **github_job("ubuntu-latest", "ruff check .")}
        ) as root:
            facts = make_context(root).facts
        shown = "; ".join(f"{folder}/ (1 line): ruff check" for folder in "abcd")
        self.assertEqual(_language_reach("Python", ".", facts), f"{shown}; and 1 more folder")

    def test_an_analyzer_on_none_of_the_example_targets_is_named_for_the_examples(self) -> None:
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e C CXX)\nadd_library(one one.cpp)\n"
            "add_library(c c.c)\nset_target_properties(c PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        core = "".join(f"int f{n}(void) {{ return {n}; }}\n" for n in range(12))
        sources = {"src/core.c": core, "examples/one.cpp": "", "examples/c.c": ""}
        configures = github_job("ubuntu-latest", "cd examples && cmake -S . -B build")
        with temp_project({"examples/CMakeLists.txt": cmake, **sources, **CLANG_TIDY_CONFIG, **configures}) as root:
            facts = make_context(root, auxiliary=("example",)).facts
        [answer] = aspect_answers(ANALYSIS, CHECKS)("C++", facts).units
        self.assertEqual((answer.unit, answer.auxiliary, answer.unapplied), ("examples", ("example",), ("clang-tidy",)))
        self.assertEqual(
            judge_analysis(answer, allow_unknown=False).message,
            "the build runs clang-tidy on none of the targets compiling the C++ files in examples",
        )


class DotnetTests(unittest.TestCase):
    def test_an_analyzer_package_reaches_only_the_projects_referencing_it(self) -> None:
        roslynator = '<PackageReference Include="Roslynator.Analyzers" Version="4.12.0" />'
        errors = "<TreatWarningsAsErrors>true</TreatWarningsAsErrors>"
        cases = (
            (
                dotnet_projects(errors, project=roslynator, other=""),
                Status.FAIL,
                "Roslynator (src/Logging/Logging.csproj) runs, but",
            ),
            (dotnet_projects(errors, project=roslynator, other=roslynator), Status.PASS, "Roslynator ("),
        )
        for files, status, message in cases:
            with self.subTest(status):
                result = checked_with_steps(static_analysis, files, "dotnet build")
                self.assertEqual(result.status, status, result)
                self.assertTrue(result.message.startswith(message), result)


CANNOT_FAIL = "cppcheck runs in CI but cannot fail it (no --error-exitcode)"


class CppcheckExitCodeTests(unittest.TestCase):
    """cppcheck exits 0 on findings unless `--error-exitcode=<n>` gives another code (#781)."""

    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, static_analysis, files)

    def test_variables_that_may_give_the_exit_code_are_named(self) -> None:
        result = run_in_every_layout(self, static_analysis, github_job("ubuntu-latest", "cppcheck $A $B src"))
        self.assertIn("whether cppcheck can fail CI: $A, $B may give its --error-exitcode", " ".join(result.details))

    def test_a_run_without_an_error_exit_code_cannot_fail_ci(self) -> None:
        for line in ("cppcheck --enable=all src", "cppcheck --error-exitcode=0 src"):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(CANNOT_FAIL, result.details)

    def test_a_variable_exit_code_or_argument_is_unknown(self) -> None:
        """A variable may give the exit code: whether the run can fail CI is not known (#781)."""
        for line in (
            "cppcheck --error-exitcode=$RC src",
            "cppcheck $CPPCHECK_ARGS src",
            "cppcheck ${{ inputs.opts }} src",
        ):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result.status, Status.UNKNOWN, result)
                self.assertNotIn(CANNOT_FAIL, result.details)

    def test_a_run_with_one_is_a_gate(self) -> None:
        result = self._run(github_job("ubuntu-latest", "cppcheck --enable=all --error-exitcode=2 src"))
        self.assertEqual(result, Result.passed("cppcheck runs"))

    def test_the_build_s_cppcheck_needs_one_too(self) -> None:
        """CMake fails the build only on cppcheck's own non-zero exit; cmake_template appends --error-exitcode=2."""
        without = self._run({"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck --enable=all)\n", **CONFIGURES})
        self.assertIn(CANNOT_FAIL, without.details, without)
        given = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n", **CONFIGURES}
        self.assertEqual(self._run(given), Result.passed("cppcheck runs"))
        appended = "set(CMAKE_CXX_CPPCHECK cppcheck --enable=all)\nlist(APPEND CMAKE_CXX_CPPCHECK --error-exitcode=2)\n"
        self.assertEqual(self._run({"CMakeLists.txt": appended, **CONFIGURES}), Result.passed("cppcheck runs"))

    def test_an_exit_code_behind_a_switch_the_configure_turns_off_is_none(self) -> None:
        """A `list(APPEND)` under `if(STRICT)` counts only where STRICT may hold (#781)."""
        lists = (
            'option(STRICT "fail on findings" ON)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n'
            "if(STRICT)\n  list(APPEND CMAKE_CXX_CPPCHECK --error-exitcode=2)\nendif()\n"
        )
        off = self._run({"CMakeLists.txt": lists, **github_job("ubuntu-latest", "cmake -S . -B b -DSTRICT=OFF")})
        self.assertIn(CANNOT_FAIL, off.details, off)
        on = self._run({"CMakeLists.txt": lists, **github_job("ubuntu-latest", "cmake -S . -B b")})
        self.assertEqual(on, Result.passed("cppcheck runs"))
        # A `list(APPEND)` the configure settles to happen adds to the one line there is.
        negated = (
            'option(LAX "x" ON)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n'
            "if(NOT LAX)\n  list(APPEND CMAKE_CXX_CPPCHECK --error-exitcode=2)\nendif()\n"
        )
        strict = self._run({"CMakeLists.txt": negated, **github_job("ubuntu-latest", "cmake -S . -B b -DLAX=OFF")})
        self.assertEqual(strict, Result.passed("cppcheck runs"))
        guarded = 'option(STRICT "x" ON)\nif(STRICT)\n  set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\nendif()\n'
        only = self._run({"CMakeLists.txt": guarded, **github_job("ubuntu-latest", "cmake -S . -B b -DSTRICT=OFF")})
        self.assertNotEqual(only.status, Status.PASS, only)

    def test_each_branch_s_cppcheck_is_one_command_line(self) -> None:
        """#781: an if/else's two `set`s are two command lines, not one; a switch not settled may leave either."""
        branches = (
            "if(STRICT)\n  set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=2)\n"
            "else()\n  set(CMAKE_CXX_CPPCHECK cppcheck)\nendif()\n"
        )
        result = self._run({"CMakeLists.txt": branches, **CONFIGURES})
        self.assertIn(CANNOT_FAIL, result.details, result)
        strict = self._run({"CMakeLists.txt": branches, **github_job("ubuntu-latest", "cmake -S . -B b -DSTRICT=ON")})
        self.assertEqual(strict, Result.passed("cppcheck runs"))
        unsettled = (
            "set(CMAKE_CXX_CPPCHECK cppcheck)\n"
            "if(STRICT)\n  list(APPEND CMAKE_CXX_CPPCHECK --error-exitcode=2)\nendif()\n"
        )
        result = self._run({"CMakeLists.txt": unsettled, **CONFIGURES})
        self.assertIn(CANNOT_FAIL, result.details, result)

    def test_each_language_s_cppcheck_needs_its_own_exit_code(self) -> None:
        """C's `CMAKE_C_CPPCHECK` exit code does not make C++'s fail (#781)."""
        lists = "set(CMAKE_C_CPPCHECK cppcheck --error-exitcode=1)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n"
        result = self._run({"CMakeLists.txt": lists, **CONFIGURES})
        self.assertIn(CANNOT_FAIL, result.details, result)
        appended = "set(CMAKE_C_CPPCHECK cppcheck)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n"
        appended += "list(APPEND CMAKE_CXX_CPPCHECK --error-exitcode=1)\n"
        result = self._run({"CMakeLists.txt": appended, **CONFIGURES})
        self.assertIn(CANNOT_FAIL, result.details, result)

    def test_a_setting_that_cannot_hold_leaves_the_rest(self) -> None:
        lists = 'option(LINT "x" ON)\nif(LINT)\n  set(CMAKE_CXX_CPPCHECK cppcheck)\nendif()\n'
        lists += "set(CMAKE_C_CPPCHECK cppcheck --error-exitcode=1)\n"
        result = self._run({"CMakeLists.txt": lists, **github_job("ubuntu-latest", "cmake -S . -B b -DLINT=OFF")})
        self.assertEqual(result, Result.passed("cppcheck runs"))

    def test_a_setting_only_some_compiler_or_platform_gives_may_hold(self) -> None:
        """The job's compilers and platforms are not known to the configure."""
        for switch in ("MSVC", "WIN32"):
            with self.subTest(switch=switch):
                lists = f"if({switch})\n  set(CMAKE_CXX_CPPCHECK cppcheck --error-exitcode=1)\nendif()\n"
                self.assertEqual(self._run({"CMakeLists.txt": lists, **CONFIGURES}), Result.passed("cppcheck runs"))

    def test_one_given_on_the_configure_command_line_counts(self) -> None:
        line = 'cmake -S . -B build "-DCMAKE_CXX_CPPCHECK=cppcheck;--error-exitcode=1"'
        self.assertEqual(self._run(github_job("ubuntu-latest", line)), Result.passed("cppcheck runs"))
        bare = self._run(github_job("ubuntu-latest", "cmake -S . -B build -DCMAKE_CXX_CPPCHECK=cppcheck"))
        self.assertIn(CANNOT_FAIL, bare.details, bare)

    def test_the_action_fails_only_with_one_in_its_other_options(self) -> None:
        """deep5050/cppcheck-action passes `other_options` to cppcheck, and adds no exit code of its own."""
        step = "jobs:\n  l:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: deep5050/cppcheck-action@v3\n"
        bare = self._run({GITHUB_WORKFLOW: step})
        self.assertIn(CANNOT_FAIL, bare.details, bare)
        given = self._run({GITHUB_WORKFLOW: step + "        with:\n          other_options: --error-exitcode=1\n"})
        self.assertEqual(given, Result.passed("cppcheck runs"))


class ActionAndAnswerTests(unittest.TestCase):
    def test_analyzer_actions_run_their_analyzers(self) -> None:
        workflow = {
            GITHUB_WORKFLOW: "jobs:\n  l:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - uses: cpp-linter/cpp-linter-action@v2\n      - uses: deep5050/cppcheck-action@v3\n"
            "        with:\n          other_options: --error-exitcode=1\n"
        }
        result = run_in_every_layout(self, static_analysis, {**CLANG_TIDY_CONFIG, **workflow})
        self.assertEqual(result, Result.passed("clang-tidy (.clang-tidy) and cppcheck run"))

    def test_a_language_no_known_analyzer_handles_is_skipped(self) -> None:
        answer = tool_answer(ANALYSIS, CHECKS, "Lang", Facts(()), ())
        self.assertEqual(judge_analysis(answer, allow_unknown=False).status, Status.SKIP)
        typed = tool_answer(TYPE_CHECK, Strictness.CHECKS, "Lang", Facts(()), ())
        self.assertEqual(judge_type_checking(typed, allow_unknown=False).message, "no known type checker handles Lang")


class PythonTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, static_analysis, files, PYTHON)

    def test_any_linter_is_enough(self) -> None:
        cases = {
            "ruff check .": "ruff check runs",
            "pylint src": "pylint runs",
            "flake8": "flake8 runs",
        }
        for command, message in cases.items():
            with self.subTest(command):
                self.assertEqual(self._run(github_job("ubuntu-latest", command)), Result.passed(message))

    def test_ruff_check_hooks_lint(self) -> None:
        hooks = (
            "ci: {}\nrepos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    hooks:\n"
            "      - id: ruff-check\n"
        )
        self.assertEqual(self._run({".pre-commit-config.yaml": hooks}), Result.passed("ruff check runs"))
        # A hook's fixes fail it, so fixing keeps the full credit.
        fixing = hooks + "        args: [--fix]\n"
        self.assertEqual(self._run({".pre-commit-config.yaml": fixing}), Result.passed("ruff check runs"))

    def test_ruff_lints_by_check_or_a_hook_running_ruff_but_not_ruff_format(self) -> None:
        hook = Origin(path=".pre-commit-config.yaml", at=("repos", 0, "hooks", 0))
        for line, from_hook, lints in (
            ("ruff check src", False, True),
            ("ruff --version", False, False),
            ("ruff --fix", True, True),
            ("ruff format --check", True, False),
            ("ruff-check", False, True),
        ):
            with self.subTest(line=line, from_hook=from_hook):
                found = ci_command(line)
                self.assertIs(ruff_check(replace(found, origin=hook) if from_hook else found), lints)

    def test_ruff_format_is_not_linting(self) -> None:
        result = self._run(github_job("ubuntu-latest", "ruff format --check"))
        self.assertEqual(result, Result.failed("no static analyzer runs", PYTHON_HINT))

    def test_a_pre_commit_hook_runs_a_linter_where_pre_commit_runs(self) -> None:
        hooks = (
            "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
            "    hooks:\n      - id: ruff\n      - id: ruff-format\n"
        )
        for files in (
            {".pre-commit-config.yaml": f"ci:\n  autoupdate_schedule: monthly\n{hooks}"},
            {".pre-commit-config.yaml": hooks, **github_job("ubuntu-latest", "pre-commit run --all-files")},
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(files), Result.passed("ruff check runs"))
        # Hooks that only contributors run locally do not count for CI.
        never = {".pre-commit-config.yaml": hooks, **github_job("ubuntu-latest", "echo built")}
        self.assertEqual(self._run(never).status, Status.FAIL)
        # pre-commit.ci skips the hooks its ci.skip names.
        skipped = {".pre-commit-config.yaml": f"ci:\n  skip: [ruff]\n{hooks}"}
        self.assertEqual(self._run(skipped).status, Status.FAIL)

    def test_fails_when_a_linter_is_configured_but_not_run(self) -> None:
        cases = {
            "pyproject.toml": ("[project]\nname = 'x'\n\n[tool.pylint.main]\njobs = 0\n", "pylint", "pyproject.toml"),
            "ruff.toml": ("line-length = 100\n", "ruff check", "ruff.toml"),
            "setup.cfg": ("[flake8]\nmax-line-length = 100\n", "flake8", "setup.cfg"),
        }
        for path, (text, linter, config) in cases.items():
            with self.subTest(path):
                expected = Result.failed(f"{linter} is configured ({config}) but does not run", PYTHON_HINT)
                self.assertEqual(self._run({path: text}), expected)

    def test_a_section_of_another_tool_is_not_a_configuration(self) -> None:
        result = self._run({"setup.cfg": "[metadata]\nname = x\n", "tox.ini": "[tox]\n"})
        self.assertEqual(result, Result.failed("no static analyzer runs", PYTHON_HINT))


class RustTests(unittest.TestCase):
    def test_clippy_runs(self) -> None:
        result = run_as(self, static_analysis, github_job("ubuntu-latest", "cargo +nightly clippy"), RUST)
        self.assertEqual(result, Result.passed("clippy runs"))

    def test_clippy_toml_configures_it(self) -> None:
        files = {"clippy.toml": "msrv = '1.80'\n", **github_job("ubuntu-latest", "cargo clippy -- -D warnings")}
        self.assertEqual(run_as(self, static_analysis, files, RUST), Result.passed("clippy (clippy.toml) runs"))

    def test_manifest_lints_configure_clippy_in_their_own_package_only(self) -> None:
        """A root package's [lints.clippy] does not configure a member; inherited [workspace.lints] does."""
        root = "[package]\nname = 'a'\nversion = '0.1.0'\n\n[workspace]\nmembers = ['member']\n"
        member = "[package]\nname = 'm'\nversion = '0.1.0'\n"
        files = {"src/lib.rs": "pub fn a() {}\n", "member/src/lib.rs": "pub fn m() {}\n"}
        cases = (
            (f"{root}\n[lints.clippy]\npedantic = 'warn'\n", member, "member: clippy runs"),
            (
                f"{root}\n[workspace.lints.clippy]\npedantic = 'warn'\n",
                f"{member}\n[lints]\nworkspace = true\n",
                "member: clippy (member/Cargo.toml) runs",
            ),
        )
        for manifest, member_manifest, message in cases:
            with self.subTest(message):
                project = {**files, "Cargo.toml": manifest, "member/Cargo.toml": member_manifest}
                result = checked_with_steps(static_analysis, project, "cargo clippy --workspace")
                self.assertIn(message, result.message)

    def test_fails_without_clippy(self) -> None:
        result = run_as(self, static_analysis, github_job("ubuntu-latest", "cargo test"), RUST)
        self.assertEqual(result, Result.failed("no static analyzer runs", RUST_HINT))


class GoTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, static_analysis, files, GO)

    def test_passes_when_more_linters_are_enabled(self) -> None:
        configurations = {
            ".golangci.yml": "linters:\n  enable:\n    - revive\n",
            ".golangci.yaml": 'version: "2"\nlinters:\n  default: all\n',
            ".golangci.toml": '[linters]\nenable = ["revive"]\n',
            ".golangci.json": '{"linters": {"enable-all": true}}',
        }
        for path, text in configurations.items():
            with self.subTest(path):
                self.assertEqual(self._run({**GOLANGCI_CI, path: text}), Result.passed(f"golangci-lint ({path}) runs"))

    def test_the_default_linters_are_static_analysis(self) -> None:
        """golangci-lint's defaults run go vet and staticcheck, which count for static analysis (upstream #248)."""
        for text in ("linters:\n  enable: []\n", 'version: "2"\nlinters:\n  default: standard\n', None):
            with self.subTest(text):
                files = GOLANGCI_CI if text is None else {**GOLANGCI_CI, ".golangci.yml": text}
                self.assertEqual(self._run(files).status, Status.PASS)

    def test_go_vet_and_staticcheck_are_static_analysis(self) -> None:
        result = self._run(github_job("ubuntu-latest", "go vet ./...", "staticcheck ./..."))
        self.assertEqual(result, Result.passed("go vet and staticcheck run"))

    def test_the_golangci_lint_action_runs_it(self) -> None:
        files = {
            GITHUB_WORKFLOW: "jobs:\n  l:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: golangci/golangci-lint-action@v8\n"
        }
        self.assertEqual(self._run({**files, ".golangci.yml": "linters:\n  enable: [revive]\n"}).status, Status.PASS)


class UnreadSettingsTests(unittest.TestCase):
    def test_an_analyzer_whose_settings_are_not_all_read_is_unknown(self) -> None:
        """clang-tidy runs through CMake, one of whose files is not read (docs/rules.md section 1, rule 3)."""
        files = {path: text for path, text in _demo("ON").items() if path != "examples/orphan.cpp"}
        # Before `add_subdirectory(examples)`, which copies the variables it has then (#818).
        files["CMakeLists.txt"] = files["CMakeLists.txt"].replace(
            "project(demo CXX)\n", "project(demo CXX)\nset(CMAKE_CXX_CLANG_TIDY clang-tidy)\n"
        )
        files = {**files, **CLANG_TIDY_CONFIG}
        [cpp] = (place for place in run_check(static_analysis, files).places if place.ecosystem == "C++")
        self.assertEqual(cpp.result.status, Status.PASS)
        files = {
            **files,
            "CMakeLists.txt": files["CMakeLists.txt"] + "include(src/x.cmake)\n",
            "src/x.cmake": "set(X (\n",
        }
        [cpp] = (place for place in run_check(static_analysis, files).places if place.ecosystem == "C++")
        self.assertEqual(cpp.result.status, Status.UNKNOWN)
        self.assertTrue(
            cpp.result.message.endswith("but whether its settings leave it in effect is unknown: a setting is not read")
        )


_PY = {"pyproject.toml": "[project]\nname = 'a'\nversion = '0'\n", "a.py": "x = 1\n"}
_JS = {"package.json": '{"name": "a", "version": "0.0.0"}\n', "a.js": "1\n"}
_RB = {"Gemfile": "source 'https://rubygems.org'\n", "a.rb": "x = 1\n"}
_SWIFT = {
    "Package.swift": '// swift-tools-version:5.9\nimport PackageDescription\nlet package = Package(name: "a")\n',
    "Sources/a/a.swift": "let x = 1\n",
}
_CELL: dict[str, object] = {
    "cell_type": "code",
    "source": ["x = 1\n"],
    "metadata": {},
    "outputs": [],
    "execution_count": None,
}
_NOTEBOOK = {"a.ipynb": json.dumps({"cells": [_CELL], "metadata": {}, "nbformat": 4, "nbformat_minor": 5})}


def _analysis(files: dict[str, str], *steps: str) -> Result:
    return run_check(static_analysis, {**files, **github_job("ubuntu-latest", *steps)})


class FixModeTests(unittest.TestCase):
    """docs/rules.md section 8, fix mode: a linter whose fixes are thrown away is WARN, failing only on what it can't
    fix; whose fixes fail the job or land, it runs the tool."""

    CASES = (
        (_PY, "ruff check --fix .", "ruff check"),
        (_NOTEBOOK, "ruff check --fix a.ipynb", "ruff check"),
        (_JS, "npx eslint --fix .", "eslint"),
        (_JS, "npx standard --fix", "standard"),
        (_JS, "npx oxlint --fix-suggestions", "oxlint"),
        (_JS, "npx biome lint --write .", "biome"),
        (_JS, "deno lint --fix", "deno lint"),
        (_JS, "npx xo --fix", "xo"),
        (_RB, "bundle exec rubocop -a", "RuboCop"),
        (_RB, "rubocop --fix-layout", "RuboCop"),
        (_RB, "standardrb --fix-unsafely", "Standard"),
    )

    def test_a_linter_fixing_what_nothing_keeps_warns(self) -> None:
        for files, step, tool in self.CASES:
            with self.subTest(step=step):
                result = _analysis(files, step)
                self.assertEqual(result.status, Status.WARN)
                self.assertEqual(result.message, f"{tool} runs, but corrects what it can and fails only on the rest")

    def test_a_linter_whose_fixes_fail_the_job_runs_the_tool(self) -> None:
        for files, step, tool in self.CASES:
            with self.subTest(step=step):
                result = _analysis(files, step, "git diff --exit-code")
                self.assertEqual(result.status, Status.PASS)
                self.assertTrue(result.message.startswith(tool), result.message)

    def test_ruff_fixes_by_its_options_or_settings(self) -> None:
        """`--fix-only` reports nothing it leaves; `--exit-non-zero-on-fix` fails on the fixes; `fix = true` fixes."""
        fixing = {**_PY, "pyproject.toml": _PY["pyproject.toml"] + "[tool.ruff]\nfix = true\n"}
        fixes_only = "ruff check runs, but only fixes what it can, and fails on nothing it leaves"
        corrects = "ruff check runs, but corrects what it can and fails only on the rest"
        for files, step, status, message in (
            (_PY, "ruff check --fix-only .", Status.WARN, fixes_only),
            (_PY, "ruff check --fix-only --exit-non-zero-on-fix .", Status.WARN, fixes_only),
            (_PY, "ruff check --fix --exit-non-zero-on-fix .", Status.PASS, "ruff check runs"),
            (fixing, "ruff check .", Status.WARN, corrects),
            (fixing, "ruff check --no-fix .", Status.PASS, "ruff check (pyproject.toml) runs"),
            (_NOTEBOOK, "ruff check --fix-only a.ipynb", Status.WARN, fixes_only),
        ):
            with self.subTest(step=step, files=sorted(files)):
                result = _analysis(files, step)
                self.assertEqual((result.status, result.message), (status, message))
        # nbQA running a formatter lints no notebook.
        self.assertEqual(_analysis(_NOTEBOOK, "nbqa black a.ipynb").status, Status.FAIL)
        # Another project's settings are not the run's: it reads those where it runs, or at the root.
        elsewhere = {**_PY, "other/ruff.toml": "fix = true\n"}
        self.assertEqual(_analysis(elsewhere, "ruff check .").status, Status.PASS)
        # A setting other than fix, or fix off, fixes nothing.
        for line in ("fix = false\n", "line-length = 100\n"):
            other = {**_PY, "pyproject.toml": _PY["pyproject.toml"] + "[tool.ruff]\n" + line}
            with self.subTest(line=line):
                self.assertEqual(_analysis(other, "ruff check .").status, Status.PASS)

    def test_swiftlint_fixing_fails_on_nothing(self) -> None:
        """`swiftlint --fix` corrects and exits 0: it counts only when its fixes are kept."""
        self.assertEqual(_analysis(_SWIFT, "swiftlint --fix").status, Status.FAIL)
        for step in ("swiftlint autocorrect", "swiftlint autocorrect --format", "swiftlint lint --autocorrect"):
            with self.subTest(step=step):
                self.assertEqual(_analysis(_SWIFT, step).status, Status.FAIL)
        self.assertEqual(_analysis(_SWIFT, "swiftlint --fix", "git diff --exit-code"), Result.passed("SwiftLint runs"))


class RubyLinterPatternTests(unittest.TestCase):
    def test_a_correcting_run_is_no_linter_run(self) -> None:
        """The patterns refuse every option the tools' claims treat as correcting."""
        for line in ("rubocop -a", "rubocop -x", "rubocop --fix-layout", "standardrb --fix-unsafely"):
            with self.subTest(line=line):
                self.assertIsNone(RUBY_LINTER.regex.search(line))
        for line in ("rubocop --format progress", "rubocop -ab", "standardrb --fixed"):
            with self.subTest(line=line):
                self.assertIsNotNone(RUBY_LINTER.regex.search(line))


class CombinedRunTests(unittest.TestCase):
    def test_a_qualifier_holds_when_every_aspect_gives_it_or_a_fix_is_not_kept(self) -> None:
        """A formatter's fixes nothing keeps enforce nothing either, so a linter's `CORRECTS` holds for the run."""
        provides: dict[str, frozenset[str]] = {}
        both = [Run(provides=provides, advisory="late"), Run(provides=provides, advisory="late")]
        self.assertEqual(_agreed(both, "advisory"), "late")
        fixing = [Run(provides=provides, advisory=CORRECTS), Run(provides=provides)]
        self.assertEqual(_agreed(fixing, "advisory"), CORRECTS)
        for field, runs in (
            ("advisory", [Run(provides=provides, advisory="late"), Run(provides=provides)]),
            ("inert", [Run(provides=provides, inert="it checks nothing"), Run(provides=provides)]),
            ("inert", [Run(provides=provides, inert=CORRECTS), Run(provides=provides)]),
        ):
            with self.subTest(field=field, runs=runs):
                self.assertEqual(_agreed(runs, field), "")


class PackageReachTests(unittest.TestCase):
    """The Cargo packages a setting reaches, from where it is written (#589)."""

    def test_cargo_configuration_reaches_the_packages_below_and_a_manifest_its_own(self) -> None:
        crates = [
            BuildTarget(origin=Origin(path=f"{folder}/Cargo.toml"), build_system="Cargo", name=name, directory=folder)
            for folder, name in (("crates/a", "a"), ("crates/b", "b"))
        ]
        other = BuildTarget(
            origin=Origin(path="crates/a/x/CMakeLists.txt"), build_system="CMake", name="c", directory="crates/a/x"
        )
        # Cargo reads crates/a/.cargo when it runs there (#968).
        run = replace(ci_command("cargo build"), directory="crates/a")
        facts = Facts([*crates, other, run])
        both, a = Reached("Cargo", frozenset({"a", "b"})), Reached("Cargo", frozenset({"a"}))
        self.assertEqual(package_reach(".cargo/config.toml", facts), both)
        self.assertEqual(package_reach("crates/a/.cargo/config.toml", facts), a)
        self.assertEqual(package_reach("crates/a/.cargo/config.toml", Facts([*crates, other])).targets, frozenset())
        # A CMake target is no package: a manifest below it is still crate a's.
        self.assertEqual(package_reach("crates/a/x/Cargo.toml", facts), a)
