"""Meson build files as a format (`meson.build`, `meson.options`, `meson_options.txt`): formatted by meson format or
muon fmt, analysed by muon analyze, and Meson's warnings fail CI."""

from __future__ import annotations

import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Result, Status
from tests.support import LayoutTestCase, ci, make_context, temp_project

_FILES = "meson.build data/meson.build meson.options"

_C = {"meson.build": "project('app', 'c')\nexecutable('app', 'main.c')\n", "main.c": "int main(void) { return 0; }\n"}


class RecognitionTests(unittest.TestCase):
    def test_meson_files_are_a_format_beside_the_language_they_build(self) -> None:
        files = {**_C, "meson_options.txt": "option('x', type: 'boolean')\n", "lib/meson.build": ""}
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, "Meson" in structure.formats), (frozenset({"C"}), True))
        self.assertEqual(structure.unrecognised_suffixes, ())

    def test_an_options_file_alone_makes_meson_files(self) -> None:
        with temp_project({"meson.options": "option('x', type: 'boolean')\n", "main.c": ""}) as root:
            self.assertIn("Meson", make_context(root).structure.formats)


class FormattingTests(LayoutTestCase, layout="Meson build files"):
    def test_meson_format_checks_with_check_only_or_check_diff(self) -> None:
        for line in ("meson format -q -r", f"meson format --check-only {_FILES}", "meson fmt -d -r"):
            with self.subTest(line=line):
                passed = Result.passed("CI enforces the meson format style")
                self.assertEqual(self._run(code_formatting, ci(line)), passed)
        styled = {"meson.format": "indent_by = '  '\n", **ci("meson format --check-diff -r")}
        self.assertEqual(self._run(code_formatting, styled).message, "meson.format is defined and CI runs meson format")

    def test_muon_fmt_checks_with_q_or_l(self) -> None:
        for line in (f"muon fmt -q {_FILES}", f"muon fmt -l {_FILES}"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)), Result.passed("CI enforces the muon style"))

    def test_a_run_on_some_files_misses_the_others(self) -> None:
        result = self._run(code_formatting, ci("muon fmt -q meson.build data/meson.build"))
        self.assertEqual(result.message, "CI enforces the muon style, but not on all the code")
        self.assertIn("no run reaches meson.options (1 lines, 25% of the Meson lines)", result.details)

    def test_rewriting_or_printing_enforces_nothing(self) -> None:
        for line in ("meson format -i -r", f"meson format --inplace {_FILES}", f"muon fmt -i {_FILES}"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)
                # Unless the job fails on what it changed.
                self.assertEqual(self._run(code_formatting, ci(line, "git diff --exit-code")).status, Status.PASS)
        for line in ("meson format meson.build", "muon fmt meson.build"):  # they print the formatted file
            with self.subTest(line=line):
                result = self._run(code_formatting, ci(line, "git diff --exit-code"))
                self.assertEqual(result.status, Status.FAIL)


class AnalysisTests(LayoutTestCase, layout="Meson build files"):
    def test_muon_analyze_is_the_static_analyzer(self) -> None:
        for line in ("muon analyze", "muon analyze -Werror"):
            with self.subTest(line=line):
                self.assertEqual(self._run(static_analysis, ci(line)), Result.passed("muon runs"))
        for line in ("muon fmt -q meson.build", "meson setup build"):
            with self.subTest(line=line):
                self.assertEqual(self._run(static_analysis, ci(line)).status, Status.FAIL)

    def test_meson_warnings_fail_ci_with_fatal_meson_warnings_or_muon_werror(self) -> None:
        for line, how in (
            ("meson setup --fatal-meson-warnings build", "meson --fatal-meson-warnings"),
            ("meson build --fatal-meson-warnings", "meson --fatal-meson-warnings"),
            ("muon analyze -Werror", "muon analyze -Werror"),
            ("muon analyze -W error", "muon analyze -Werror"),
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self._run(warnings_as_errors, ci(line)),
                    Result.passed(f"warnings are treated as errors with {how}"),
                )
        for line in (
            "meson setup build",
            "muon analyze",
            "muon analyze -W no-unused-variable",
            "meson setup -Dwerror=true build",
        ):
            with self.subTest(line=line):
                self.assertEqual(self._run(warnings_as_errors, ci(line)).status, Status.FAIL)


class BesideCTests(unittest.TestCase):
    def test_a_c_projects_meson_files_are_judged_beside_its_c(self) -> None:
        files = {**_C, ".clang-format": "BasedOnStyle: LLVM\n"}
        with temp_project({**files, **ci("clang-format --dry-run -Werror main.c")}) as root:
            result = code_formatting.run(make_context(root))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("Meson: CI never runs meson format or muon", result.message)
        steps = ("clang-format --dry-run -Werror main.c", "meson format -q -r")
        with temp_project({**files, **ci(*steps)}) as root:
            self.assertEqual(code_formatting.run(make_context(root)).status, Status.PASS)


if __name__ == "__main__":
    unittest.main()
