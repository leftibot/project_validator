"""An analyzer's checks named by its own command line: the run needs no defining file (upstream #780)."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.c_family.clang_tidy import _command_options
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Result, Status
from tests.support import ci, command, make_context, temp_project

CXX = {"src/a.cpp": "int main() { return 0; }\n"}
CMAKE = "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\n{tidy}add_executable(app src/a.cpp)\n"
BUILD = "cmake -S . -B build\ncmake --build build"
DEFAULTS = "clang-tidy has no configuration of its checks, so it runs only its defaults"


def _judged(files: Mapping[str, str]) -> Result:
    """The C++ result of static-analysis in a project of `files`."""
    with temp_project({**CXX, **files}) as root:
        result = static_analysis.run(make_context(root))
    return next((place.result for place in result.places if place.ecosystem == "C++"), result)


class ClangTidyCommandTests(unittest.TestCase):
    def test_a_clang_tidy_command_gives_it_the_words_before_the_separator(self) -> None:
        for line, words in (
            ("clang-tidy-18 --checks=* a.cpp -- -Iinc", ("clang-tidy-18", "--checks=*", "a.cpp")),
            ("/usr/bin/clang-tidy a.cpp", ("/usr/bin/clang-tidy", "a.cpp")),
            ("echo --checks=* a.cpp", ()),  # another program gives clang-tidy nothing
        ):
            with self.subTest(line=line):
                self.assertEqual(_command_options(command(line)), words)


class ClangTidyChecksTests(unittest.TestCase):
    def test_a_run_that_names_its_checks_runs_them(self) -> None:
        """EnergyPlus has no `.clang-tidy`: its run turns the defaults off and names the checks of a module."""
        for run in (
            "run-clang-tidy-22 -load=tidy.so -checks='-*,energyplus-*' -p build src/",
            "clang-tidy -checks='-*,bugprone-*' src/a.cpp",
            "clang-tidy --checks=bugprone-* src/a.cpp",
            "clang-tidy -checks bugprone-* src/a.cpp",
            "clang-tidy --config='{Checks: bugprone-*}' src/a.cpp",
            "clang-tidy -config='{Checks: bugprone-*}' src/a.cpp",
            "clang-tidy --config-file=tidy.yml src/a.cpp",
            "clang-tidy -config-file tidy.yml src/a.cpp",
        ):
            with self.subTest(run=run):
                self.assertEqual(_judged(ci(run)), Result.passed("clang-tidy runs"))

    def test_a_run_that_names_none_runs_its_defaults(self) -> None:
        for run in (
            "clang-tidy src/a.cpp",
            "clang-tidy -p build --fix src/a.cpp",
            "clang-tidy -checks= src/a.cpp",
            "clang-tidy --warnings-as-errors=* src/a.cpp",
            "clang-tidy src/a.cpp -- -checks=bugprone-*",  # an argument of the compiler
        ):
            with self.subTest(run=run):
                result = _judged(ci(run))
                self.assertEqual((result.status, result.message), (Status.WARN, f"clang-tidy runs, but {DEFAULTS}"))

    def test_the_build_s_clang_tidy_command_names_them_too(self) -> None:
        named = "clang-tidy;-checks=-*,bugprone-*"
        for files in (
            {"CMakeLists.txt": CMAKE.format(tidy=""), **ci(f"cmake -S . -B build '-DCMAKE_CXX_CLANG_TIDY={named}'")},
            {"CMakeLists.txt": CMAKE.format(tidy=f'set(CMAKE_CXX_CLANG_TIDY "{named}")\n'), **ci(BUILD)},
            {
                "CMakeLists.txt": CMAKE.format(tidy="set(CMAKE_CXX_CLANG_TIDY clang-tidy --config-file=t.yml)\n"),
                **ci(BUILD),
            },
        ):
            with self.subTest(files=files):
                self.assertEqual(_judged(files).message, "clang-tidy runs")
        for files in (
            {"CMakeLists.txt": CMAKE.format(tidy=""), **ci("cmake -S . -B build -DCMAKE_CXX_CLANG_TIDY=clang-tidy")},
            {"CMakeLists.txt": CMAKE.format(tidy="set(CMAKE_CXX_CLANG_TIDY clang-tidy -p build)\n"), **ci(BUILD)},
        ):
            with self.subTest(files=files):
                self.assertEqual(_judged(files).message, f"clang-tidy runs, but {DEFAULTS}")

    def test_a_build_ci_does_not_configure_names_nothing_for_another_run(self) -> None:
        named = 'set(CMAKE_CXX_CLANG_TIDY "clang-tidy;-checks=-*,bugprone-*")\n'
        files = {"CMakeLists.txt": CMAKE.format(tidy=named), **ci("clang-tidy src/a.cpp")}
        self.assertEqual(_judged(files).message, f"clang-tidy runs, but {DEFAULTS}")

    def test_one_run_that_names_them_is_enough(self) -> None:
        both = ci("clang-tidy src/a.cpp\nclang-tidy -checks=bugprone-* src/a.cpp")
        self.assertEqual(_judged(both), Result.passed("clang-tidy runs"))

    def test_a_defining_file_is_still_named(self) -> None:
        for run in ("clang-tidy -checks=cert-* src/a.cpp", "clang-tidy src/a.cpp"):
            with self.subTest(run=run):
                files = {".clang-tidy": 'Checks: "bugprone-*"\n', **ci(run)}
                self.assertEqual(_judged(files), Result.passed("clang-tidy (.clang-tidy) runs"))


if __name__ == "__main__":
    unittest.main()
