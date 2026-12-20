from __future__ import annotations

import unittest

from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.go import GO
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts
from project_validator.facts.analysis import ANALYSIS, CHECKS, TYPE_CHECK, Strictness
from project_validator.policy.analysis import judge_analysis, judge_type_checking
from project_validator.questions.tooling import aspect_answers, tool_answer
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
from tests.test_uncompiled import _demo

C_HINT = (
    "consider running clang-tidy (CMAKE_CXX_CLANG_TIDY, checks chosen in a .clang-tidy), cppcheck "
    "(CMAKE_CXX_CPPCHECK) or scan-build --status-bugs (the Clang Static Analyzer) in CI"
)
PYTHON_HINT = "consider running ruff check, pylint or flake8 in CI"
RUST_HINT = "consider running cargo clippy in CI"
DEFAULTS = "{} has no configuration of its checks, so it runs only its defaults"
CLANG_TIDY_CONFIG = {".clang-tidy": "Checks: 'bugprone-*'\n"}
GOLANGCI_CI = github_job("ubuntu-latest", "golangci-lint run ./...")
CONFIGURES = github_job("ubuntu-latest", "cmake -S . -B build")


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
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck)\n", **CONFIGURES}
        self.assertEqual(self._run(cmake), Result.passed("cppcheck runs"))

    def test_a_configured_analyzer_that_does_not_run_beside_one_that_does_passes(self) -> None:
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck)\n", **CONFIGURES}
        self.assertEqual(self._run({**CLANG_TIDY_CONFIG, **cmake}), Result.passed("cppcheck runs"))

    def test_fails_when_only_a_configuration_exists(self) -> None:
        expected = Result.failed("clang-tidy is configured (.clang-tidy) but does not run", C_HINT)
        self.assertEqual(self._run(CLANG_TIDY_CONFIG), expected)

    def test_a_cmake_variable_runs_an_analyzer_only_where_ci_configures_the_build(self) -> None:
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CPPCHECK cppcheck)\n"}
        self.assertEqual(self._run(cmake), Result.failed("no static analyzer runs", C_HINT))
        on_the_command_line = github_job(
            "ubuntu-latest", "cmake -S . -B b -DCMAKE_CXX_CLANG_TIDY=clang-tidy && cppcheck ."
        )
        self.assertEqual(self._run({**CLANG_TIDY_CONFIG, **on_the_command_line}).status, Status.PASS)

    def test_warns_when_clang_tidy_runs_without_a_configuration(self) -> None:
        files = {
            "CMakeLists.txt": "set(CMAKE_CXX_CLANG_TIDY clang-tidy)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n",
            **CONFIGURES,
        }
        expected = Result.warned(
            f"clang-tidy and cppcheck run, but {DEFAULTS.format('clang-tidy')}", C_HINT, cause="core-only"
        )
        self.assertEqual(self._run(files), expected)

    def test_a_rest_warning_beside_a_command_not_read_is_unknown(self) -> None:
        """The command may define its checks (docs/rules.md section 1, rule 2)."""
        files = {
            "CMakeLists.txt": "set(CMAKE_CXX_CLANG_TIDY clang-tidy)\nset(CMAKE_CXX_CPPCHECK cppcheck)\n",
            **github_job("ubuntu-latest", "cmake -S . -B build && ${{ inputs.more }}"),
        }
        result = self._run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(
            result.message.startswith("clang-tidy and cppcheck run, but whether its rest is in place is unknown")
        )
        allowed = run_in_every_layout(self, static_analysis, files, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.WARN)

    def test_an_analyzer_target_property_counts_only_where_every_target_gets_it(self) -> None:
        """uber/h3 sets C_CLANG_TIDY on its library only: its apps and tests are not analysed."""
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nadd_library(core core.cpp)\n"
            "add_executable(app main.cpp)\nset_target_properties({} PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        files = {"core.cpp": "int f() { return 1; }\n", "main.cpp": "int main() {}\n", **CLANG_TIDY_CONFIG}
        cases = (
            ("core", "the build runs clang-tidy on only some of the targets compiling the C++ files here"),
            ("core app", "clang-tidy (.clang-tidy) runs"),
        )
        for targets, message in cases:
            with self.subTest(targets):
                project = {**files, "CMakeLists.txt": cmake.format(targets)}
                result = checked_with_steps(static_analysis, project, "cmake -S . -B build")
                self.assertIn(f"C++: {message}", result.message)

    def test_an_analyzer_on_only_some_example_targets_is_named_for_the_examples(self) -> None:
        cmake = (
            "cmake_minimum_required(VERSION 3.20)\nproject(e CXX)\nadd_library(one one.cpp)\n"
            "add_executable(two two.cpp)\nset_target_properties(one PROPERTIES CXX_CLANG_TIDY clang-tidy)\n"
        )
        sources = {"src/core.c": "int f(void) { return 1; }\n", "examples/one.cpp": "", "examples/two.cpp": ""}
        configures = github_job("ubuntu-latest", "cd examples && cmake -S . -B build")
        with temp_project({"examples/CMakeLists.txt": cmake, **sources, **CLANG_TIDY_CONFIG, **configures}) as root:
            facts = make_context(root, auxiliary=("example",)).facts
        [answer] = aspect_answers(ANALYSIS, CHECKS)("C++", facts).units
        self.assertEqual((answer.unit, answer.auxiliary, answer.unapplied), ("examples", ("example",), ("clang-tidy",)))


class DotnetTests(unittest.TestCase):
    def test_an_analyzer_package_counts_only_where_every_project_references_it(self) -> None:
        roslynator = '<PackageReference Include="Roslynator.Analyzers" Version="4.12.0" />'
        cases = (
            (dotnet_projects(project=roslynator, other=""), Status.FAIL, "the build runs Roslynator on only some"),
            (dotnet_projects(project=roslynator, other=roslynator), Status.PASS, "Roslynator ("),
        )
        for files, status, message in cases:
            with self.subTest(status):
                result = checked_with_steps(static_analysis, files, "dotnet build")
                self.assertEqual(result.status, status, result)
                self.assertTrue(result.message.startswith(message), result)


class ActionAndAnswerTests(unittest.TestCase):
    def test_analyzer_actions_run_their_analyzers(self) -> None:
        workflow = {
            GITHUB_WORKFLOW: "jobs:\n  l:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - uses: cpp-linter/cpp-linter-action@v2\n      - uses: deep5050/cppcheck-action@v3\n"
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
        files["CMakeLists.txt"] += "set(CMAKE_CXX_CLANG_TIDY clang-tidy)\n"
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
