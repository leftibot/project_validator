"""A target of sources that are no file of the project compiles none of it (#726, docs/reading.md)."""

from __future__ import annotations

import unittest

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.core import Status
from tests.support import ci, run_check, said

WARNINGS = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"
# The files a target may compile without the warnings lack them (#938).
UNSET = "but a target compiles 1 file without the setting"


def _beside(other: str, **files: str) -> dict[str, str]:
    """The issue's project: the warnings reach its own target `app`, and `other` defines a target beside it."""
    return {
        "CMakeLists.txt": (
            "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\n"
            "add_library(warnings INTERFACE)\n"
            f"target_compile_options(warnings INTERFACE {WARNINGS})\n"
            f"{other}\n"
            "add_executable(app src/main.cpp)\n"
            "target_link_libraries(app PRIVATE warnings)\n"
        ),
        "src/main.cpp": "int main() { return 0; }\n",
        **ci("cmake -S . -B build", "cmake --build build"),
        **files,
    }


class OutsideSourcesTests(unittest.TestCase):
    def test_a_target_of_sources_outside_the_project_compiles_none_of_its_files(self) -> None:
        """A fetched dependency's, the build directory's, a file a build step writes: the warnings need not reach
        it."""
        for other in (
            'add_library(dep STATIC "${dep_SOURCE_DIR}/dep.cpp")',
            "add_library(made ${CMAKE_CURRENT_BINARY_DIR}/made.cpp)",
            "add_library(written gen/parser.cpp)",
        ):
            with self.subTest(other=other):
                result = run_check(compiler_warnings, _beside(other))
                self.assertEqual(result.status, Status.PASS, said(result))

    def test_a_target_of_vendored_sources_compiles_none_of_the_project_s_own(self) -> None:
        vendored = {"third_party/dep/dep.cpp": "int dep() { return 0; }\n"}
        result = run_check(compiler_warnings, _beside("add_library(dep third_party/dep/dep.cpp)", **vendored))
        self.assertEqual(result.status, Status.PASS, said(result))

    def test_a_target_listing_some_of_its_sources_compiles_those(self) -> None:
        """More may stand behind its variable, but the files below it are not taken for its own."""
        part = {"part.c": "int part(void) { return 0; }\n"}
        result = run_check(compiler_warnings, _beside("enable_language(C)\nadd_library(part part.c ${MORE})", **part))
        found = {place.ecosystem: place.result.status for place in result.places}
        self.assertEqual(found, {"C": Status.FAIL, "C++": Status.PASS}, said(result))

    def test_a_target_whose_sources_are_not_read_may_compile_the_files_below_it(self) -> None:
        """A glob, a variable nothing read sets, no source at all: the warnings must reach it too, or its files' lines
        are absent."""
        for other in (
            "file(GLOB MORE src/*.cpp)\nadd_library(more ${MORE})",
            "add_library(more ${MORE})",
            "add_library(more)",
        ):
            with self.subTest(other=other):
                result = run_check(compiler_warnings, _beside(other))
                self.assertEqual(result.status, Status.FAIL, said(result))
                self.assertIn(UNSET, said(result))
