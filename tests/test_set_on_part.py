"""A setting the build applies to some targets only: the lines of the files the others compile are absent, the rest
keep theirs (#938, docs/rules.md section 4)."""

from __future__ import annotations

import unittest

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.core import Status
from project_validator.questions import Answer
from project_validator.questions.practices import practice_answer
from tests.support import ci, make_context, run_check, said, temp_project

WARNINGS = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"
FLAGS = f"strict compiler warning flags are enabled: {WARNINGS}"
HINT = "apply the setting to every target compiling them (docs/reading.md)"
LINE = "int f() { return 0; }\n"


def _project(*others: str, **files: str) -> dict[str, str]:
    """The warnings on target `app` (src/main.cpp), and none on `more`, which compiles `others`."""
    return {
        "CMakeLists.txt": (
            "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\n"
            f"add_executable(app src/main.cpp)\ntarget_compile_options(app PRIVATE {WARNINGS})\n"
            f"add_library(more {' '.join(others)})\n"
        ),
        "src/main.cpp": LINE,
        **dict.fromkeys(others, LINE),
        **ci("cmake -S . -B build", "cmake --build build"),
        **files,
    }


class SetOnPartTests(unittest.TestCase):
    def test_the_files_a_target_compiles_without_the_setting_are_named_and_absent(self) -> None:
        others = [f"src/more{number}.cpp" for number in range(1, 7)]
        result = run_check(compiler_warnings, _project(*others))
        self.assertEqual(result.status, Status.FAIL, said(result))
        self.assertEqual(result.message, f"{FLAGS}, but more compiles 6 files without the setting")
        self.assertEqual(result.details, (*others[:5], "and 1 more", HINT))
        # Of the seven one-line files, main.cpp's line keeps the warnings; the rest are absent, on no other cause.
        [place] = result.places
        rounded = tuple((causes, round(lines, 9)) for causes, lines in place.result.histogram)
        self.assertEqual(rounded, (((), round(1 / 7, 9)), (("absent",), round(6 / 7, 9))))
        self.assertEqual(place.result.causes, ())
        # Five files are all named.
        five = run_check(compiler_warnings, _project(*others[:5]))
        self.assertEqual(five.details, (*others[:5], HINT))

    def test_a_setting_on_each_target_reaches_them_all_and_is_named_once(self) -> None:
        files = _project("src/more.cpp")
        files["CMakeLists.txt"] += f"target_compile_options(more PRIVATE {WARNINGS})\n"
        with temp_project(files) as root:
            facts = make_context(root).facts
        answer = practice_answer("compiler-warnings", "C++", facts, ".")
        if answer is None:
            self.fail("compiler-warnings asks C++")
        self.assertEqual((answer.answer, answer.unset), (Answer.YES, frozenset()))
        [compiled] = answer.compiled
        self.assertEqual(compiled.found, tuple((flag, ("CMakeLists.txt",)) for flag in WARNINGS.split()))

    def test_a_ci_build_setting_it_reaches_every_target(self) -> None:
        flags = f'cmake -S . -B build -DCMAKE_CXX_FLAGS="{WARNINGS}"'
        result = run_check(compiler_warnings, _project("src/more.cpp", **ci(flags, "cmake --build build")))
        self.assertEqual((result.status, result.message), (Status.PASS, FLAGS), said(result))

    def test_a_result_already_unknown_is_left_as_it_is(self) -> None:
        """A CMake file not read may undo the flags (docs/rules.md section 1, rule 3): unknown, whatever their reach."""
        files = _project("src/more.cpp", **{"src/extra.cmake": "set(X (\n"})
        files["CMakeLists.txt"] += "include(src/extra.cmake)\n"
        result = run_check(compiler_warnings, files)
        self.assertEqual(result.status, Status.UNKNOWN, said(result))
        self.assertNotIn("without the setting", result.message)

    def test_a_breached_file_counts_once_beside_the_files_without_the_setting(self) -> None:
        """src/quiet.cpp's two lines are lost to its suppression (#932); of the two left, src/more.cpp's lacks the
        warnings."""
        quiet = '#pragma GCC diagnostic ignored "-Wconversion"\n' + LINE
        result = run_check(compiler_warnings, _project("src/quiet.cpp", "src/more.cpp", **{"src/quiet.cpp": quiet}))
        self.assertEqual(
            result.message,
            f"{FLAGS}, but 1 suppression gives no reason and more compiles 1 file without the setting",
            said(result),
        )
        self.assertEqual(
            result.details, ("src/quiet.cpp:1: a compiler suppression gives no reason", "src/more.cpp", HINT)
        )
        [place] = result.places
        self.assertEqual(place.result.histogram, (((), 1 / 4), (("absent",), 3 / 4)))

    def test_only_the_targets_of_the_files_counted_are_named(self) -> None:
        """#727: a test target without the warnings is the test code's, not named beside the product's files."""
        files = _project("src/more.cpp", "tests/t.cpp")
        files["CMakeLists.txt"] = files["CMakeLists.txt"].replace(
            "add_library(more src/more.cpp tests/t.cpp)\n",
            "add_library(more src/more.cpp)\nadd_executable(tests tests/t.cpp)\n",
        )
        result = run_check(compiler_warnings, files)
        product = [place.result.message for place in result.places if not place.auxiliary]
        self.assertEqual(product, [f"{FLAGS}, but more compiles 1 file without the setting"], said(result))

    def test_the_targets_without_the_setting_are_named(self) -> None:
        """#727: two targets compile src/more.cpp without the warnings `app` has. Up to three are named, more are
        counted."""
        files = _project("src/more.cpp")
        files["CMakeLists.txt"] += "add_library(other src/more.cpp)\n"
        two = run_check(compiler_warnings, files)
        self.assertEqual(two.message, f"{FLAGS}, but more and other compile 1 file without the setting", said(two))
        files["CMakeLists.txt"] += "".join(f"add_library(more{number} src/more.cpp)\n" for number in range(1, 4))
        five = run_check(compiler_warnings, files)
        self.assertEqual(five.message, f"{FLAGS}, but 5 targets compile 1 file without the setting", said(five))


if __name__ == "__main__":
    unittest.main()
