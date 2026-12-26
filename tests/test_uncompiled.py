"""Source files no CI build compiles (#717, docs/reading.md): no target lists one, or every target that
does is behind a switch no CI configure turns on. Unknown where a target's sources are not all read."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.sanitizers import sanitizers
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Options, Status
from project_validator.facts.compiled import Unlisted
from project_validator.questions.compiled import uncompiled
from tests.support import ci, github_job, make_context, project_facts, run_check, temp_project

ORPHAN = "examples/orphan.cpp: no target lists it"
APART = "examples/used.cpp: no CI configure builds its target used (none configures examples/)"
BEHIND = "examples/used.cpp: no CI configure builds its target used (it needs DEMO_BUILD_EXAMPLES)"
CONFIGURES = ci("cmake -Werror=dev -S . -B build", "cmake --build build")
OPTION = 'option(DEMO_BUILD_EXAMPLES "Build the examples" OFF)\n'


def _demo(examples: str = "OFF", more: str = "") -> dict[str, str]:
    """The issue's project: the examples are behind an option, and one of them is in no target."""
    return {
        "CMakeLists.txt": (
            "cmake_minimum_required(VERSION 3.21)\nproject(demo CXX)\n"
            "add_compile_options(-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror)\n"
            "add_library(demo src/demo.cpp)\n"
            + OPTION.replace("OFF", examples)
            + "if(DEMO_BUILD_EXAMPLES)\n  add_subdirectory(examples)\nendif()\n"
            + more
        ),
        "examples/CMakeLists.txt": "add_executable(used used.cpp)\n",
        "src/demo.cpp": "int demo() { return 0; }\n",
        "examples/used.cpp": "int main() { return 0; }\n",
        "examples/orphan.cpp": "int main() { return 1; }\n",
        **CONFIGURES,
    }


def _apart(examples: str = "add_executable(used used.cpp)\n") -> dict[str, str]:
    """The examples as a CMake project of their own, which the root never adds."""
    root = "cmake_minimum_required(VERSION 3.21)\nproject(demo CXX)\nadd_library(demo src/demo.cpp)\n"
    return {**_demo(), "CMakeLists.txt": root, "examples/CMakeLists.txt": f"project(examples CXX)\n{examples}"}


GLOB = "file(GLOB MORE tools/*.cpp)\nadd_library(tools ${MORE})\n"


def _found(files: Mapping[str, str], language: str = "C++") -> tuple[str, ...]:
    found = uncompiled(language, ".", project_facts(files), lost=frozenset())
    return () if found is None else found.files


def _unread(files: Mapping[str, str]) -> tuple[str, ...] | None:
    """The targets whose sources were not all read, when a file is named; None when none is."""
    found = uncompiled("C++", ".", project_facts(files), lost=frozenset())
    return None if found is None else found.unread


class UncompiledPlacesTests(unittest.TestCase):
    """The uncompiled files of a unit's product code, or of the named code a place is about (#714)."""

    def _files(self, unit: str, auxiliary: tuple[str, ...], extra: Mapping[str, str] | None = None) -> tuple[str, ...]:
        with temp_project({**_demo(), **(extra or {})}) as root:
            facts = make_context(root, auxiliary=("examples/orphan.cpp",)).facts
        found = uncompiled("C++", unit, facts, lost=frozenset(), auxiliary=auxiliary)
        return () if found is None else found.files

    def test_named_code_is_left_to_its_own_place(self) -> None:
        self.assertEqual(self._files(".", ()), (BEHIND,))
        self.assertEqual(self._files(".", ("examples/orphan.cpp",)), (ORPHAN,))

    def test_another_unit_s_files_are_its_own(self) -> None:
        """A Python package's C++ extension is its unit's, not the root's."""
        python = {"py/pyproject.toml": "[project]\nname = 'py'\n", "py/ext.cpp": "int e() { return 0; }\n"}
        self.assertEqual(self._files(".", (), python), (BEHIND,))


class UncompiledTests(unittest.TestCase):
    def test_a_file_in_no_target_and_one_whose_target_is_behind_an_option_ci_leaves_off(self) -> None:
        self.assertEqual(_found(_demo()), (ORPHAN, BEHIND))

    def test_an_option_a_ci_configure_turns_on_builds_its_targets(self) -> None:
        on = ci("cmake -S . -B build -DDEMO_BUILD_EXAMPLES=ON")
        self.assertEqual(_found({**_demo(), **on}), (ORPHAN,))
        off = ci("cmake -S . -B build -DDEMO_BUILD_EXAMPLES=OFF")
        self.assertEqual(_found({**_demo("ON"), **off}), (ORPHAN, BEHIND))

    def test_an_option_on_by_default_builds_its_targets(self) -> None:
        self.assertEqual(_found(_demo("ON")), (ORPHAN,))

    def test_one_ci_job_building_a_target_is_enough(self) -> None:
        matrix = {"examples": ["OFF", "ON"]}
        jobs = github_job(
            "ubuntu-latest", "cmake -S . -B build -DDEMO_BUILD_EXAMPLES=${{ matrix.examples }}", matrix=matrix
        )
        self.assertEqual(_found({**_demo(), **jobs}), (ORPHAN,))

    def test_a_target_behind_the_other_side_of_a_switch(self) -> None:
        more = 'option(DEMO_MINIMAL "" ON)\nif(NOT DEMO_MINIMAL)\n  add_executable(full full.cpp)\nendif()\n'
        found = _found({**_demo("ON", more), "full.cpp": "int main() { return 2; }\n"})
        behind = "full.cpp: no CI configure builds its target full (it needs NOT DEMO_MINIMAL)"
        self.assertEqual(found, (ORPHAN, behind))

    def test_a_switch_nothing_settles_may_hold(self) -> None:
        more = "if(BUILD_TESTING)\n  add_executable(check check.cpp)\nendif()\n"
        self.assertEqual(_found({**_demo("ON", more), "check.cpp": "int main() { return 3; }\n"}), (ORPHAN,))

    def test_an_option_a_preset_turns_on_may_hold(self) -> None:
        presets = {"configurePresets": [{"name": "ci", "cacheVariables": {"DEMO_BUILD_EXAMPLES": "ON"}}]}
        files = {**_demo(), "CMakePresets.json": json.dumps(presets), **ci("cmake --preset ci")}
        self.assertEqual(_found(files), (ORPHAN,))

    def test_a_file_one_built_target_lists_is_compiled(self) -> None:
        more = "add_executable(again examples/used.cpp)\n"
        self.assertEqual(_found(_demo("OFF", more)), (ORPHAN,))

    def test_without_a_ci_configure_only_a_file_in_no_target_is_named(self) -> None:
        self.assertEqual(_found({**_demo(), **ci("make")}), (ORPHAN,))

    def test_a_configure_of_the_folder_itself_builds_its_targets(self) -> None:
        """`cmake -S examples`: the examples as a project of their own, whatever the root's option says."""
        own = {"examples/CMakeLists.txt": "project(examples CXX)\nadd_executable(used used.cpp)\n"}
        for configure in (
            "cmake -S examples -B build/examples",
            "cmake -Sexamples -B build/examples",
            "cmake -B build/examples examples",
            "cd examples && cmake -G Ninja .",
        ):
            with self.subTest(configure=configure):
                files = {**_demo(), **own, **ci("cmake -S . -B build", configure)}
                self.assertEqual(_found(files), (ORPHAN,))

    def test_a_configure_of_a_folder_builds_the_targets_below_it_only(self) -> None:
        deep = {
            "examples/CMakeLists.txt": "project(examples CXX)\nadd_executable(used used.cpp)\nadd_subdirectory(deep)\n",
            "examples/deep/CMakeLists.txt": "add_executable(deep deep.cpp)\n",
            "examples/deep/deep.cpp": "int main() { return 5; }\n",
        }
        below = {**_demo(), **deep, **ci("cmake -S . -B build", "cmake -S examples -B build/examples")}
        self.assertEqual(_found(below), (ORPHAN,))
        above = {**_demo(), **deep, **ci("cmake -S . -B build", "cmake -S examples/deep -B build/deep")}
        self.assertEqual(_found(above), (ORPHAN, BEHIND))

    def test_the_root_is_configured_from_a_build_folder_or_without_naming_it(self) -> None:
        for configure in (
            "cmake -B build",
            "mkdir build && cd build && cmake .. -G Ninja",
            "cmake --preset ci",
            "cmake --graphviz deps.dot .",
        ):
            with self.subTest(configure=configure):
                self.assertEqual(_found({**_demo(), **ci(configure)}), (ORPHAN, BEHIND))

    def test_a_configure_of_another_project_builds_none_of_them(self) -> None:
        tools = {"tools/CMakeLists.txt": "project(tools CXX)\nadd_executable(tool tool.cpp)\n", "tools/tool.cpp": ""}
        files = {**_demo(), **tools, **ci("cmake -S . -B build", "cmake -S tools -B build/tools")}
        self.assertEqual(_found(files), (ORPHAN, BEHIND))

    def test_a_project_of_its_own_that_no_ci_job_configures_is_not_built(self) -> None:
        self.assertEqual(_found(_apart()), (ORPHAN, APART))
        both = ci("cmake -S . -B build", "cmake -S examples -B build/examples")
        self.assertEqual(_found({**_apart(), **both}), (ORPHAN,))
        alone = ci("cmake -S examples -B build/examples")
        root = "src/demo.cpp: no CI configure builds its target demo (none configures the root)"
        self.assertEqual(_found({**_apart(), **alone}), (ORPHAN, root))

    def test_a_project_of_its_own_keeps_its_switches(self) -> None:
        fancy = 'option(FANCY "The fancy one" OFF)\nif(FANCY)\n  add_executable(used used.cpp)\nendif()\n'
        off = ci("cmake -S . -B build", "cmake -S examples -B build/examples")
        needs = "examples/used.cpp: no CI configure builds its target used (it needs FANCY)"
        self.assertEqual(_found({**_apart(fancy), **off}), (ORPHAN, needs))
        on = ci("cmake -S . -B build", "cmake -S examples -B build/examples -DFANCY=ON")
        self.assertEqual(_found({**_apart(fancy), **on}), (ORPHAN,))
        self.assertEqual(_found(_apart(fancy)), (ORPHAN, APART))
        # One job that configures it is enough to hold its switches against it.
        job = {"runs-on": "ubuntu-latest", "steps": [{"run": "cmake -S examples -B build"}]}
        other = {".github/workflows/examples.yml": json.dumps({"jobs": {"examples": job}})}
        self.assertEqual(_found({**_apart(fancy), **other}), (ORPHAN, needs))

    def test_a_target_two_projects_define_is_built_by_either(self) -> None:
        files = _apart("add_executable(used used.cpp)\nadd_subdirectory(../shared shared)\n")
        files["CMakeLists.txt"] += "add_subdirectory(shared)\n"
        files["shared/CMakeLists.txt"] = "add_library(shared shared.cpp)\n"
        files["shared/shared.cpp"] = "int shared() { return 2; }\n"
        root = "src/demo.cpp: no CI configure builds its target demo (none configures the root)"
        self.assertEqual(_found({**files, **ci("cmake -S examples -B build/examples")}), (ORPHAN, root))
        self.assertEqual(_found({**files, **ci("cmake -S . -B build")}), (ORPHAN, APART))

    def test_each_target_s_own_reason_is_said(self) -> None:
        files = _apart("add_executable(used used.cpp ../src/twice.cpp)\n")
        files["CMakeLists.txt"] += OPTION + "if(DEMO_BUILD_EXAMPLES)\n  add_executable(twice src/twice.cpp)\nendif()\n"
        files["src/twice.cpp"] = "int main() { return 2; }\n"
        twice = (
            "src/twice.cpp: no CI configure builds its targets twice and used "
            "(they need DEMO_BUILD_EXAMPLES; none configures examples/)"
        )
        self.assertEqual(_found(files), (ORPHAN, APART, twice))

    def test_a_configure_of_a_folder_that_is_no_cmake_project_holds_nothing_against_any_target(self) -> None:
        """A generated folder, one outside the project, or a path not read: what it configures is not known."""
        for source in ("generated", "/opt/demo", "..", '"$SOURCES"', "${{ github.workspace }}", "cmake", "site"):
            with self.subTest(source=source):
                others = {"cmake/extra.cmake": "set(EXTRA ON)\n", "site/package.json": '{"name": "site"}\n'}
                files = {**_apart(), **others, **ci("cmake -S . -B build", f"cmake -S {source} -B build/other")}
                self.assertEqual(_found(files), (ORPHAN,))

    def test_a_job_whose_compiler_is_not_known_may_build_any_target(self) -> None:
        self.assertEqual(_found({**_demo(), **github_job("self-hosted", "cmake -S . -B build")}), (ORPHAN,))

    def test_a_build_type_ci_names_is_asked_too(self) -> None:
        release = ci("cmake -S . -B build -DCMAKE_BUILD_TYPE=Release")
        self.assertEqual(_found({**_demo(), **release}), (ORPHAN, BEHIND))

    def test_an_option_s_default_is_taken_for_the_job_s_build_type_platform_and_compiler(self) -> None:
        here = ci("cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug")
        other = github_job("windows-latest", "cmake -S . -B build -DCMAKE_BUILD_TYPE=Release")
        for test in (
            'CMAKE_BUILD_TYPE STREQUAL "Debug"',
            'CMAKE_SYSTEM_NAME STREQUAL "Linux"',
            'CMAKE_CXX_COMPILER_ID STREQUAL "GNU"',
        ):
            option = f'if({test})\n  option(DEMO_BUILD_EXAMPLES "" ON)\nelse()\n  {OPTION}endif()\n'
            files = _demo()
            files["CMakeLists.txt"] = files["CMakeLists.txt"].replace(OPTION, option)
            with self.subTest(test=test):
                self.assertEqual(_found({**files, **here}), (ORPHAN,))
                self.assertEqual(_found({**files, **other}), (ORPHAN, BEHIND))

    def test_a_target_behind_two_switches_needs_both(self) -> None:
        nested = (
            'option(DEMO_MORE "" OFF)\nif(DEMO_BUILD_EXAMPLES)\n  if(DEMO_MORE)\n    add_executable(more more.cpp)\n'
        )
        found = _found({**_demo("OFF", f"{nested}  endif()\nendif()\n"), "more.cpp": "int main() { return 4; }\n"})
        behind = "more.cpp: no CI configure builds its target more (it needs DEMO_BUILD_EXAMPLES and DEMO_MORE)"
        self.assertEqual(found, (ORPHAN, BEHIND, behind))

    def test_two_targets_behind_switches_are_named_together(self) -> None:
        more = 'option(DEMO_TOOLS "" OFF)\nif(DEMO_TOOLS)\n  add_executable(tool examples/used.cpp)\nendif()\n'
        behind = (
            "examples/used.cpp: no CI configure builds its targets used and tool "
            "(they need DEMO_BUILD_EXAMPLES or DEMO_TOOLS)"
        )
        self.assertEqual(_found(_demo("OFF", more)), (ORPHAN, behind))

    def test_the_share_of_the_lines_a_build_may_compile(self) -> None:
        files = project_facts({**_demo("ON"), "src/demo.cpp": "int demo()\n{\n  return 0;\n}\n"})
        found = uncompiled("C++", ".", files, lost=frozenset())
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found.compiled if found else 0, 5 / 6)
        # Of the lines not lost already (#932): src/demo.cpp's 4 are; examples/used.cpp's 1 of 2 compiles.
        kept = uncompiled("C++", ".", files, lost=frozenset({"src/demo.cpp"}))
        self.assertEqual((kept.files, kept.compiled) if kept else None, ((ORPHAN,), 0.5))
        lost = frozenset({"src/demo.cpp", "examples/used.cpp", "examples/orphan.cpp"})
        everything = uncompiled("C++", ".", files, lost=lost)
        self.assertEqual(everything.compiled if everything else None, 1.0)  # nothing kept is left out

    def test_a_file_with_no_lines_holds_nothing_to_compile(self) -> None:
        self.assertIsNone(
            uncompiled("C++", ".", project_facts({**_demo("ON"), "examples/orphan.cpp": ""}), lost=frozenset())
        )


class CertainTests(unittest.TestCase):
    """Nothing is said that the build files do not settle."""

    def test_a_file_a_build_file_names_may_be_compiled(self) -> None:
        """`qt_add_executable(gui orphan.cpp)`: a command the reader does not know may compile it."""
        self.assertEqual(_found(_demo("ON", "qt_add_executable(gui examples/orphan.cpp)\n")), ())

    def test_a_file_a_cmake_module_names_may_be_compiled(self) -> None:
        module = {"cmake/extra.cmake": "qt_add_executable(gui ${CMAKE_SOURCE_DIR}/examples/orphan.cpp)\n"}
        self.assertEqual(_found({**_demo("ON", "include(cmake/extra.cmake)\n"), **module}), ())

    def test_a_file_another_build_system_s_file_names_may_be_compiled(self) -> None:
        setup = (
            'from setuptools import Extension, setup\nsetup(ext_modules=[Extension("x", ["examples/orphan.cpp"])])\n'
        )
        self.assertEqual(_found({**_demo("ON"), "setup.py": setup, "x/__init__.py": ""}), ())

    def test_a_build_system_of_another_language_settles_nothing_here(self) -> None:
        rust = {"Cargo.toml": '[package]\nname = "x"\n', "src/lib.rs": "pub fn x() {}\n"}
        self.assertEqual(_found({**_demo(), **rust}), (ORPHAN, BEHIND))

    def test_a_file_another_source_includes_is_compiled_there(self) -> None:
        for include in ('#include "../examples/orphan.cpp"', "# include <orphan.cpp>"):
            with self.subTest(include=include):
                including = {"src/demo.cpp": f"{include}\nint demo() {{ return 0; }}\n"}
                self.assertEqual(_found({**_demo("ON"), **including}), ())
        other = {"src/demo.cpp": '#include "not_orphan.cpp"\n// orphan.cpp\nint demo() { return 0; }\n'}
        self.assertEqual(_found({**_demo("ON"), **other}), (ORPHAN,))
        shared = {"include/all.h": '#include "../examples/orphan.cpp"\n'}
        self.assertEqual(_found({**_demo("ON"), **shared}), ())

    def test_a_target_whose_sources_are_not_all_read_is_named_with_the_files(self) -> None:
        """Such a target may compile any file: whether the files are compiled is not known."""
        for more, unread in (
            (GLOB, ("tools (${MORE})",)),
            ("add_library(tools)\n", ("tools (none is listed)",)),
            ("add_library(tools ${A} tools.cpp ${B})\nadd_library(more ${A})\n", ("tools (${A}, ${B})", "more (${A})")),
        ):
            with self.subTest(more=more):
                files = _demo("OFF", more)
                self.assertEqual(_found(files), (ORPHAN, BEHIND))
                self.assertEqual(_unread(files), unread)

    def test_a_target_that_lists_all_it_compiles_leaves_it_certain(self) -> None:
        """A dependency's file and a generated one have literal names: neither can be the file in no target."""
        more = "add_library(fetched ${dep_SOURCE_DIR}/dep.cpp ${CMAKE_CURRENT_BINARY_DIR}/made.cpp)\n"
        self.assertEqual(_found(_demo("OFF", more)), (ORPHAN, BEHIND))
        self.assertEqual(_unread(_demo("OFF", more)), ())
        self.assertEqual(_unread(_demo()), ())

    def test_nothing_is_unknown_when_each_file_is_in_a_built_target(self) -> None:
        files = {name: text for name, text in _demo("ON", GLOB).items() if name != "examples/orphan.cpp"}
        self.assertIsNone(_unread(files))

    def test_a_build_system_whose_reader_does_not_say_what_it_read_settles_nothing(self) -> None:
        files = {
            "meson.build": "project('demo', 'cpp')\nlibrary('demo', 'src/demo.cpp')\n",
            "src/demo.cpp": "int demo() { return 0; }\n",
            "src/orphan.cpp": "int orphan() { return 1; }\n",
        }
        self.assertEqual(_found(files), ())
        self.assertEqual(list(project_facts(files).of(Unlisted)), [])

    def test_nothing_is_said_when_another_build_system_builds_the_language(self) -> None:
        self.assertEqual(_found({**_demo(), "Makefile": "all:\n\t$(CXX) examples/*.cpp\n"}), ())
        self.assertEqual(_found({**_demo(), "BUILD.bazel": ""}), ())

    def test_a_build_system_that_compiles_no_c_or_c_plus_plus_changes_nothing(self) -> None:
        """A `package.json` names no language, and npm compiles none of these (`policy/compiled_sources.toml`)."""
        self.assertEqual(_found({**_demo(), "site/package.json": '{"name": "site"}\n'}), (ORPHAN, BEHIND))

    def test_headers_and_templates_are_compiled_where_they_are_included(self) -> None:
        headers = {"include/demo.hpp": "int demo();\n", "include/demo.ipp": "\n", "include/demo.h": "\n"}
        self.assertEqual(_found({**_demo("ON"), **headers}), (ORPHAN,))

    def test_only_product_code_is_judged(self) -> None:
        others = {"tests/check.cpp": "int main() { return 0; }\n", "third_party/lib/lib.cpp": "int lib;\n"}
        self.assertEqual(_found({**_demo("ON"), **others}), (ORPHAN,))

    def test_c_files_are_judged_as_c(self) -> None:
        files = {
            "CMakeLists.txt": "project(demo C)\nadd_library(demo src/demo.c)\n",
            "src/demo.c": "int demo(void) { return 0; }\n",
            "src/spare.c": "int spare(void) { return 0; }\n",
            **CONFIGURES,
        }
        self.assertEqual(_found(files, "C"), ("src/spare.c: no target lists it",))
        self.assertEqual(_found(files), ())


class UnlistedFactsTests(unittest.TestCase):
    """The facts name every file a build lists in no target, whatever its role; vendored code is not read."""

    OTHERS: Mapping[str, str] = {
        "tests/check.cpp": "int main() { return 0; }\n",
        "third_party/lib/lib.cpp": "int lib;\n",
        "include/demo.hpp": "int demo();\n",
    }

    def _unlisted(self, files: Mapping[str, str]) -> list[tuple[str, str]]:
        return [(found.build_system, found.origin.path) for found in project_facts(files).of(Unlisted)]

    def test_each_file_no_target_lists(self) -> None:
        found = self._unlisted({**_demo(), **self.OTHERS})
        self.assertEqual(found, [("CMake", "examples/orphan.cpp"), ("CMake", "tests/check.cpp")])

    def test_a_name_counts_only_as_a_whole_path_word(self) -> None:
        """`util.cpp` and `metadata.c` do not name `util.c` and `data.c` (#813)."""
        build = "project(demo C CXX)\nadd_executable(a src/main.c src/util.cpp src/metadata.c src/my-data.c)\n"
        names = ("main.c", "util.cpp", "metadata.c", "my-data.c", "util.c", "data.c")
        files = {"CMakeLists.txt": build, **{f"src/{name}": "int x;\n" for name in names}}
        self.assertEqual(self._unlisted(files), [("CMake", "src/data.c"), ("CMake", "src/util.c")])

    def test_a_build_directory_is_no_file_to_read(self) -> None:
        files = {**_demo(), "App.xcodeproj/project.pbxproj": "// !$*UTF8*$!\n"}
        self.assertEqual(self._unlisted(files), [("CMake", "examples/orphan.cpp")])

    def test_the_same_when_a_target_does_not_list_all_it_compiles(self) -> None:
        """What that leaves unknown is the question's to say."""
        found = self._unlisted({**_demo("OFF", "add_library(tools ${MORE})\n"), **self.OTHERS})
        self.assertEqual(found, [("CMake", "examples/orphan.cpp"), ("CMake", "tests/check.cpp")])


class JudgedTests(unittest.TestCase):
    """The checks of what the build compiles fail for such files, keeping the credit for the rest."""

    FLAGS = "strict compiler warning flags are enabled: -Wall -Wextra -Wpedantic -Wshadow -Wconversion"

    def test_compiler_warnings_fails_naming_each_file_and_why(self) -> None:
        files = {**_demo(), "src/demo.cpp": "int demo()\n{\n  return 0;\n}\n"}
        result = run_check(compiler_warnings, files)
        self.assertEqual((result.status, result.causes), (Status.FAIL, ()))
        self.assertEqual(result.message, f"{self.FLAGS}, but no CI build compiles 2 files")
        self.assertEqual(result.details, (ORPHAN, BEHIND, "compile each in a CI build, or remove it"))
        # Four of the six C++ lines are compiled.
        self.assertAlmostEqual(result.fill, 4 / 6)

    def test_warnings_as_errors_fails_for_one_file(self) -> None:
        result = run_check(warnings_as_errors, _demo("ON"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "CMake: warnings are treated as errors with cmake -Werror=dev; "
            "C++: warnings are treated as errors with -Werror, but no CI build compiles 1 file",
        )
        self.assertEqual(result.details, (f"C++: {ORPHAN}", "C++: compile each in a CI build, or remove it"))

    def test_a_warning_keeps_half_the_credit_of_what_is_compiled(self) -> None:
        files = _demo("ON")
        files["CMakeLists.txt"] = files["CMakeLists.txt"].replace(" -Wconversion", "")
        result = run_check(compiler_warnings, files)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message, "missing compiler warning flags: -Wconversion, but no CI build compiles 1 file"
        )
        self.assertAlmostEqual(result.fill, 0.5 * 2 / 3)
        # The compiled lines keep what holds them below the bar; the rest are absent (#937).
        [place] = result.places
        self.assertEqual(
            [(causes, round(part, 4)) for causes, part in place.result.histogram],
            [(("core-only",), round(2 / 3, 4)), (("absent",), round(1 / 3, 4))],
        )

    def test_a_check_a_suppression_fails_names_the_files_too(self) -> None:
        """Both faults are said at once: fixing the one must not uncover the other."""
        quiet = '#pragma GCC diagnostic ignored "-Wconversion"\nint demo() { return 0; }\n'
        result = run_check(compiler_warnings, {**_demo("ON"), "src/demo.cpp": quiet})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message, f"{self.FLAGS}, but 1 suppression gives no reason and no CI build compiles 1 file"
        )
        self.assertEqual(
            result.details,
            (
                "src/demo.cpp:1: a compiler suppression gives no reason",
                ORPHAN,
                "compile each in a CI build, or remove it",
            ),
        )
        # Every requirement at once (#932): of the four C++ lines, src/demo.cpp's 2 breach and the orphan's 1 is not
        # compiled.
        self.assertAlmostEqual(result.fill, 1 / 4)

    def test_named_code_s_breached_lines_are_lost_once(self) -> None:
        """In named code, a suppressed file's lines are lost to the breach, not kept as compiled (#714)."""
        quiet = '#pragma GCC diagnostic ignored "-Wconversion"\nint demo() { return 0; }\n'
        files = {**_demo("ON"), "src/demo.cpp": quiet, "src/extra.cpp": "int extra() { return 0; }\n"}
        with temp_project(files) as root:
            result = compiler_warnings.run(make_context(root, auxiliary=("src/",)))
        named = result.places[-1]
        self.assertEqual(named.auxiliary, ("src/",))
        self.assertEqual(
            named.result.details,
            (
                "src/demo.cpp:1: a compiler suppression gives no reason",
                "src/extra.cpp: no target lists it",
                "compile each in a CI build, or remove it",
            ),
        )
        self.assertEqual(named.result.fill, 0.0)

    def test_named_code_is_judged_for_its_own_files_a_target_compiles_without_the_setting(self) -> None:
        """Each place names only its own files a target compiles without the setting (#714, #938)."""
        flags = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"
        cmake = (
            "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\nadd_executable(app src/main.cpp)\n"
            f"target_compile_options(app PRIVATE {flags})\nadd_library(more src/more.cpp tools/gen.cpp)\n"
        )
        line = "int f() { return 0; }\n"
        files = {
            "CMakeLists.txt": cmake,
            "src/main.cpp": line,
            "src/more.cpp": line,
            "tools/gen.cpp": line,
            **CONFIGURES,
        }
        with temp_project(files) as root:
            result = compiler_warnings.run(make_context(root, auxiliary=("tools/",)))
        hint = "apply the setting to every target compiling them (docs/reading.md)"
        self.assertEqual(
            [place.result.details for place in result.places], [("src/more.cpp", hint), ("tools/gen.cpp", hint)]
        )

    def test_each_unit_counts_only_its_own_files(self) -> None:
        """Two units: a's file compiled without the setting weighs against a's lines alone; each names its own file no
        build compiles (#714)."""
        flags = "-Wall -Wextra -Wpedantic -Wshadow -Wconversion"
        line = "int f() { return 0; }\n"
        files = {
            "a/CMakeLists.txt": "project(a CXX)\nadd_executable(app main.cpp)\n"
            f"target_compile_options(app PRIVATE {flags})\nadd_library(more more.cpp)\n",
            "a/main.cpp": line,
            "a/more.cpp": line,
            "b/CMakeLists.txt": f"project(b CXX)\nadd_compile_options({flags})\nadd_executable(b main.cpp)\n",
            "b/main.cpp": line * 10,
            **ci("cmake -S a -B build-a", "cmake -S b -B build-b"),
        }
        with temp_project(files) as root:
            placed = {place.unit: place.result for place in compiler_warnings.run(make_context(root)).places}
        self.assertAlmostEqual(placed["a"].fill, 0.5)
        orphans = {**files, "a/orphan.cpp": line, "b/orphan.cpp": line}
        with temp_project(orphans) as root:
            placed = {place.unit: place.result for place in compiler_warnings.run(make_context(root)).places}
        self.assertEqual([placed[unit].message.endswith("no CI build compiles 1 file") for unit in "ab"], [True, True])

    def test_a_source_list_not_read_leaves_the_check_unknown(self) -> None:
        result = run_check(compiler_warnings, _demo("OFF", GLOB))
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertEqual(
            result.message,
            f"{self.FLAGS}, but whether a CI build compiles 2 files is unknown: a target's sources are not read",
        )
        self.assertEqual(
            result.details,
            (
                "not read: the sources of tools (${MORE})",
                ORPHAN,
                BEHIND,
                "list each target's sources by name, or compile each file in a CI build",
                "pass --allow-unknown to judge only what could be read",
            ),
        )
        self.assertEqual(result.fill, 0)

    def test_allowing_unknowns_judges_what_was_read(self) -> None:
        with temp_project(_demo("OFF", GLOB)) as root:
            result = compiler_warnings.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual((result.status, result.message, result.details), (Status.PASS, self.FLAGS, ()))

    def test_allowing_unknowns_still_fails_what_is_certain(self) -> None:
        with temp_project(_demo()) as root:
            result = compiler_warnings.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, f"{self.FLAGS}, but no CI build compiles 2 files")

    def test_a_check_a_suppression_fails_says_what_is_unknown_too(self) -> None:
        quiet = '#pragma GCC diagnostic ignored "-Wconversion"\nint demo() { return 0; }\n'
        result = run_check(compiler_warnings, {**_demo("ON", GLOB), "src/demo.cpp": quiet})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            f"{self.FLAGS}, but 1 suppression gives no reason and whether a CI build compiles 1 file is not known",
        )
        self.assertEqual(
            result.details,
            (
                "src/demo.cpp:1: a compiler suppression gives no reason",
                "not read: the sources of tools (${MORE})",
                ORPHAN,
                "list each target's sources by name, or compile each file in a CI build",
            ),
        )

    def test_an_unknown_judgement_still_fails_for_files_no_build_compiles(self) -> None:
        """A defect the repository shows fails whatever is unknown (docs/rules.md section 1, rule 1)."""
        files = {**_demo(), **ci("cmake -Werror=dev -S . -B build", "cmake --build build", "${{ inputs.flags }}")}
        files["CMakeLists.txt"] = files["CMakeLists.txt"].replace("add_compile_options(-Wall", "message(-Wall")
        result = run_check(compiler_warnings, files)
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(
            result.message.endswith(
                "is unknown: some of what it runs could not be read, but no CI build compiles 2 files"
            )
        )
        self.assertEqual(result.details[-3:], (ORPHAN, BEHIND, "compile each in a CI build, or remove it"))

    def test_a_check_that_already_fails_says_what_it_said(self) -> None:
        files = _demo()
        files["CMakeLists.txt"] = files["CMakeLists.txt"].replace("add_compile_options(", "message(")
        result = run_check(compiler_warnings, files)
        self.assertEqual(result.status, Status.FAIL)
        self.assertNotIn("no CI build compiles", result.message)

    def test_a_project_ci_compiles_in_full_passes(self) -> None:
        files = {name: text for name, text in _demo("ON").items() if name != "examples/orphan.cpp"}
        result = run_check(compiler_warnings, files)
        self.assertEqual((result.status, result.message), (Status.PASS, self.FLAGS))

    def test_only_the_checks_of_what_the_build_compiles_fail(self) -> None:
        self.assertNotIn("no CI build compiles", run_check(sanitizers, _demo()).message)

    def test_more_files_than_are_shown_are_counted(self) -> None:
        hint = "compile each in a CI build, or remove it"
        for spares, rest in ((4, (hint,)), (5, ("and 1 more", hint)), (6, ("and 2 more", hint))):
            with self.subTest(spares=spares):
                spare = {f"tools/spare{number}.cpp": "int spare;\n" for number in range(spares)}
                result = run_check(compiler_warnings, {**_demo("ON"), **spare})
                self.assertEqual(result.message, f"{self.FLAGS}, but no CI build compiles {spares + 1} files")
                self.assertEqual(result.details[5:], rest)


if __name__ == "__main__":
    unittest.main()
