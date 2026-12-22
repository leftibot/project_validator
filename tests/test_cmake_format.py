"""CMake code as a format: recognised by `CMakeLists.txt` and `*.cmake`, formatted by gersemi or cmake-format and
linted by cmake-lint or cmakelint, beside the language it builds."""

from __future__ import annotations

import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from tests.support import ci, make_context, run_in_layout, temp_project

MODULES = "CMake modules"


def _hook(repo: str, hook: str) -> dict[str, str]:
    return {".pre-commit-config.yaml": f"repos:\n  - repo: {repo}\n    rev: v1\n    hooks:\n      - id: {hook}\n"}


class RecognitionTests(unittest.TestCase):
    def test_cmake_code_is_a_format_beside_the_language_it_builds(self) -> None:
        files = {"CMakeLists.txt": "project(app CXX)\n", "cmake/Warnings.cmake": "", "src/main.cpp": ""}
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, "CMake" in structure.formats), (frozenset({"C++"}), True))
        self.assertEqual(structure.unrecognised_suffixes, ())


class CMakeFormattingTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, MODULES, selected, files)

    def test_gersemi_and_cmake_format_check_the_formatting(self) -> None:
        for line in ("gersemi --check .", "gersemi --check --diff CMakeLists.txt cmake"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)), Result.passed("CI enforces the gersemi style"))
        unmaintained = ci("cmake-format --check CMakeLists.txt cmake/Shop.cmake")
        warned = self._run(code_formatting, unmaintained)  # cmake-format is unmaintained
        self.assertEqual((warned.status, warned.causes), (Status.WARN, ("weaker-tool",)))
        styled = {".gersemirc": "line_length: 100\n", **ci("gersemi --check .")}
        self.assertEqual(self._run(code_formatting, styled).message, ".gersemirc is defined and CI runs gersemi")
        # Rewriting the files without failing on what changed enforces nothing.
        # gersemi exits 0 with `--diff` alone (#905).
        for line in ("gersemi -i .", "cmake-format -i CMakeLists.txt", "gersemi --diff ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)
        # Without `-i`, gersemi prints the code and changes no file, so a diff after it shows nothing.
        self.assertEqual(self._run(code_formatting, ci("gersemi .", "git diff --exit-code")).status, Status.FAIL)
        self.assertEqual(self._run(code_formatting, ci("gersemi -i .", "git diff --exit-code")).status, Status.PASS)

    def test_the_pre_commit_hooks_format_where_ci_runs_them(self) -> None:
        for hook, status in (
            (_hook("https://github.com/BlankSpruce/gersemi", "gersemi"), Status.PASS),
            (_hook("https://github.com/cheshirekow/cmake-format-precommit", "cmake-format"), Status.WARN),
        ):
            with self.subTest(hook=hook):
                result = self._run(code_formatting, {**hook, **ci("pre-commit run --all-files")})
                self.assertEqual(result.status, status, result)

    def test_cmake_lint_and_cmakelint_lint_it(self) -> None:
        both = "CMakeLists.txt cmake/Shop.cmake"
        self.assertEqual(self._run(static_analysis, ci(f"cmakelint {both}")), Result.passed("cmakelint runs"))
        self.assertEqual(self._run(static_analysis, ci(f"cmake-lint {both}")).status, Status.WARN)  # unmaintained
        self.assertEqual(self._run(static_analysis, ci("cmake -B build")).status, Status.FAIL)

    def test_a_linter_given_part_of_the_cmake_code_reaches_that_part(self) -> None:
        for line, missed in (
            ("cmakelint CMakeLists.txt", "cmake/"),
            ("cmakelint cmake/Shop.cmake", "CMakeLists.txt"),
        ):
            with self.subTest(line=line):
                result = self._run(static_analysis, ci(line))
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn(f"no run reaches {missed}", result.details[0])  # a build file is the format's code

    def test_cmake_warnings_are_errors_with_werror_dev(self) -> None:
        """`cmake -Werror=dev` (or a preset's `errors: {dev: true}`) makes CMake's warnings errors; without it,
        warnings-as-errors fails."""
        passed = Result.passed("warnings are treated as errors with cmake -Werror=dev")
        self.assertEqual(self._run(warnings_as_errors, ci("cmake -S . -B build -Werror=dev")), passed)
        presets = {
            "CMakePresets.json": '{"version": 6, "configurePresets": [{"name": "ci", "errors": {"dev": true}}]}\n'
        }
        self.assertEqual(self._run(warnings_as_errors, {**presets, **ci("cmake --preset ci")}).status, Status.PASS)
        for line in ("cmake -S . -B build", "cmake -S . -B build -Wdev"):
            with self.subTest(line=line):
                self.assertEqual(self._run(warnings_as_errors, ci(line)).status, Status.FAIL)

    def test_a_cxx_projects_cmake_code_is_judged_beside_its_cxx(self) -> None:
        """A C++ project's CMake code is asked to be formatted and linted, as its C++ is."""
        files = {
            "CMakeLists.txt": "project(app CXX)\nadd_executable(app src/main.cpp)\n",
            "src/main.cpp": "int main() {}\n",
            ".clang-format": "BasedOnStyle: LLVM\n",
        }
        with temp_project({**files, **ci("clang-format --dry-run -Werror src/main.cpp")}) as root:
            result = code_formatting.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("CMake: CI never runs gersemi or cmake-format", result.message)
        with temp_project({**files, **ci("clang-format --dry-run -Werror src/main.cpp", "gersemi --check .")}) as root:
            self.assertEqual(code_formatting.run(make_context(root)).status, Status.PASS)
