"""Reading CMake projects: evaluation, what commands set, presets, and custom targets."""

from __future__ import annotations

import json
import unittest
import uuid
from dataclasses import dataclass, replace
from unittest import mock

from project_validator.build_systems import cmake
from project_validator.build_systems.cmake import evaluation
from project_validator.build_systems.cmake.commands import _no_op
from project_validator.build_systems.cmake.evaluation import first_searched
from project_validator.build_systems.cmake.presets import (
    ConfigurePreset,
    preset_build_types,
    preset_facts,
    whole_build_settings,
)
from project_validator.build_systems.cmake.values import Item
from project_validator.build_systems.model import own_build_files
from project_validator.checks.tests_run import tests_run
from project_validator.core import Result, Status
from project_validator.facts import Command, Fact, Facts, Origin, PartlyRead, Setting, Unknown, conditions
from project_validator.facts.build import Applies, BuildSetting, BuildTarget, BuildUse, CompilerOption
from project_validator.facts.conditions import DIMENSIONS, either, requiring
from project_validator.facts.dependencies import Declared
from project_validator.facts.testing import NativeModule
from project_validator.limits import CMAKE_NESTING
from project_validator.parsing import Span
from project_validator.runner import run_check
from tests.support import build_setting, github_job, make_context, project_facts, temp_project
from tests.support import command as ci_command

# Every value of a dimension, as the profiles have extended it.
COMPILERS, PLATFORMS = DIMENSIONS["compilers"], DIMENSIONS["platforms"]
ANY = Applies()
MSVC = Applies(compilers=frozenset({"msvc"}))
NOT_MSVC = Applies(compilers=frozenset(COMPILERS) - {"msvc"})
GCC = Applies(compilers=frozenset({"gcc"}))
HOST = "${hostSystemName}"


@dataclass(frozen=True)
class _At:
    """Equal to the origin of the invocation `name` on `line` of `path`, wherever on the line it starts and ends."""

    path: str
    name: str
    line: int

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Origin) or other.span is None:
            return NotImplemented if not isinstance(other, Origin) else False
        return (other.path, other.at, other.span.line) == (self.path, (self.name,), self.line)

    def __hash__(self) -> int:
        return hash((self.path, self.name, self.line))


def _lines(*lines: str) -> str:
    return "".join(f"{line}\n" for line in lines)


def _facts(files: dict[str, str]) -> tuple[Fact, ...]:
    return cmake._evaluated(files).facts


def _listed(*lines: str) -> tuple[Fact, ...]:
    return _facts({"CMakeLists.txt": _lines(*lines)})


def _options(found: tuple[Fact, ...]) -> list[tuple[str, str | None, Applies]]:
    return [(fact.option, fact.target, fact.applies) for fact in found if isinstance(fact, CompilerOption)]


def _settings(found: tuple[Fact, ...], name: str) -> list[tuple[str, Applies, bool]]:
    settings = (fact for fact in found if isinstance(fact, BuildSetting) and fact.name == name)
    return [(fact.value, fact.applies, fact.default) for fact in settings]


def _requiring(*requirements: str, compilers: frozenset[str] | None = None) -> Applies:
    return Applies(compilers=compilers, requires=frozenset(requirements))


class NoOpTests(unittest.TestCase):
    def test_a_program_that_does_nothing_under_any_of_its_names(self) -> None:
        """`true.exe` is `true` (#857: `facts.arguments.program`)."""
        for command, expected in (
            (("true",), True),
            (("true.exe",), True),
            (("C:\\bin\\true.exe",), True),
            (("cmake", "-E", "echo", "x"), True),
            (("cmake", "-E"), False),
            (("ctest",), False),
        ):
            with self.subTest(command=command):
                self.assertEqual(_no_op(command), expected)


class SharedReaderTests(unittest.TestCase):
    def test_own_build_files_by_name_or_glob_not_vendored(self) -> None:
        """#863: the files CMake, Meson, Autotools and plain make read."""
        files = {"CMakeLists.txt": "a", "cmake/x.cmake": "b", "third_party/y/CMakeLists.txt": "c", "z.txt": "d"}
        with temp_project(files) as root:
            found = own_build_files(make_context(root).project, ("CMakeLists.txt", "*.cmake"))
        self.assertEqual(found, {"CMakeLists.txt": "a", "cmake/x.cmake": "b"})

    def test_the_first_name_find_program_searches_for(self) -> None:
        """#863: the evaluation and the collector both read it."""
        self.assertEqual(evaluation.first_searched(["V", "valgrind"]), "valgrind")
        self.assertEqual(evaluation.first_searched(["V", "NAMES", "a", "b", "PATHS", "x"]), "a")
        self.assertIsNone(evaluation.first_searched(["V"]))
        self.assertIsNone(evaluation.first_searched(["V", "NAMES"]))


class BranchTests(unittest.TestCase):
    def test_each_branch_sets_options_in_its_builds(self) -> None:
        found = _listed(
            "if(MSVC)",
            "  add_compile_options(/W4)",
            'elseif(CMAKE_CXX_COMPILER_ID STREQUAL "GNU")',
            "  add_compile_options(-Wall)",
            "else()",
            "  add_compile_options(-Wextra [[-Wshadow]])",
            "endif()",
        )
        others = Applies(compilers=frozenset(COMPILERS) - {"msvc", "gcc"})
        expected = [("/W4", None, MSVC), ("-Wall", None, GCC), ("-Wextra", None, others), ("-Wshadow", None, others)]
        self.assertEqual(_options(found), expected)

    def test_an_option_the_build_cannot_decide_is_required(self) -> None:
        found = _listed('option(STRICT "" ON)', "if(STRICT)", "  add_compile_options(-Werror)", "endif()", "option()")
        self.assertEqual(_options(found), [("-Werror", None, _requiring("STRICT"))])
        self.assertEqual(_settings(found, "STRICT"), [("ON", ANY, True)])

    def test_an_option_without_a_default_is_off(self) -> None:
        found = _listed('option(QUIET "be quiet")', "if(QUIET)", "  add_compile_options(-w)", "endif()")
        self.assertEqual(_settings(found, "QUIET"), [("OFF", ANY, True)])
        self.assertEqual(_options(found), [("-w", None, _requiring("QUIET"))])

    def test_loops_run_for_each_item(self) -> None:
        found = _listed(
            "set(FLAGS -Wall -Wextra)",
            "foreach(FLAG ${FLAGS})",
            "  add_compile_options(${FLAG})",
            "endforeach()",
            "foreach(FLAG IN LISTS FLAGS ITEMS -Wshadow)",
            "  target_compile_options(app PRIVATE ${FLAG})",
            "endforeach()",
            "foreach(I RANGE 3)",
            "  add_compile_options(-O${I})",
            "endforeach()",
            "foreach()",
            "endforeach()",
        )
        self.assertEqual(
            _options(found),
            [
                ("-Wall", None, ANY),
                ("-Wextra", None, ANY),
                ("-Wall", "app", ANY),
                ("-Wextra", "app", ANY),
                ("-Wshadow", "app", ANY),
                ("-O${I}", None, ANY),
            ],
        )

    def test_a_loop_runs_only_for_the_items_of_its_builds(self) -> None:
        found = _listed(
            "if(MSVC)",
            "  set(FLAGS /W4)",
            "else()",
            "  foreach(FLAG IN LISTS FLAGS)",
            "    add_compile_options(${FLAG})",
            "  endforeach()",
            "endif()",
        )
        self.assertEqual(_options(found), [])

    def test_while_and_block(self) -> None:
        found = _listed(
            "while(KEEP_GOING)",
            "  add_compile_options(-g)",
            "endwhile()",
            "block()",
            "  add_compile_options(-fPIC)",
            "endblock()",
        )
        self.assertEqual(_options(found), [("-g", None, _requiring("KEEP_GOING")), ("-fPIC", None, ANY)])

    def test_deep_nesting_is_unknown_or_noted_not_a_crash(self) -> None:
        """Too deep to parse or evaluate, the file says so, whichever Python's nesting stops."""
        for text in (
            "if(A)\n" * 5000 + "endif()\n" * 5000,
            "foreach(i 1)\n" * 5000 + "endforeach()\n" * 5000,
            "if(" + "(" * 5000 + "A" + ")" * 5000 + ")\nendif()\n",
        ):
            with self.subTest(text=text[:20]):
                found = _facts({"CMakeLists.txt": "project(x)\n" + text})
                reasons = [fact.reason for fact in found if isinstance(fact, Unknown | PartlyRead)]
                self.assertEqual(reasons, ["nested too deeply to read"])

    def test_too_deep_to_parse_is_unknown_and_too_deep_to_evaluate_noted(self) -> None:
        """Too deep to parse, the file is unknown; too deep to evaluate, it is read in part: a note (#852). Raised
        here: mutation testing raises the recursion limit, so no real depth is sure to reach it."""
        files = {"CMakeLists.txt": "project(x)\n"}
        for patched, kind in (("parse", Unknown), ("step", PartlyRead)):
            with self.subTest(patched=patched), mock.patch.object(evaluation, patched, side_effect=RecursionError):
                found = [(type(fact), fact.reason) for fact in _facts(files) if isinstance(fact, Unknown | PartlyRead)]
            self.assertEqual(found, [(kind, "nested too deeply to read")])

    def test_a_deeply_nested_generator_expression_is_kept_as_written(self) -> None:
        expression = "$<$<BOOL:1>:" * 2000 + "-W" + ">" * 2000
        found = _listed("add_executable(a a.c)", f"target_compile_options(a PRIVATE {expression})")
        self.assertEqual([option for option, _, _ in _options(found)], [expression])


class VariableTests(unittest.TestCase):
    def test_a_variable_holds_each_value_in_the_builds_it_is_set_in(self) -> None:
        found = _listed(
            "set(WARNINGS -Wall)",
            "if(MSVC)",
            "  set(WARNINGS /W4)",
            "endif()",
            "list(APPEND WARNINGS -Wextra)",
            "list(PREPEND WARNINGS -Wshadow)",
            "list(INSERT WARNINGS 0 -Wundef)",
            "list(REMOVE_ITEM WARNINGS -Wundef)",
            "list(LENGTH WARNINGS COUNT)",
            "list(APPEND)",
            "add_compile_options(${WARNINGS})",
        )
        self.assertEqual(
            _options(found),
            [("-Wall", None, NOT_MSVC), ("/W4", None, MSVC), ("-Wextra", None, ANY), ("-Wshadow", None, ANY)],
        )

    def test_flags_variables_are_options(self) -> None:
        found = _listed(
            'set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -Wall")',
            "if(MSVC)",
            '  string(APPEND CMAKE_CXX_FLAGS " /W4")',
            "endif()",
            'set(CMAKE_C_FLAGS_DEBUG "-O0")',
            'set(CMAKE_EXE_LINKER_FLAGS "-pie")',
            "string(TOLOWER X Y)",
        )
        cxx, c = frozenset({"C++"}), frozenset({"C"})
        expected = [
            ("-Wall", None, Applies(languages=cxx)),
            ("/W4", None, Applies(compilers=frozenset({"msvc"}), languages=cxx)),
            ("-O0", None, Applies(configurations=frozenset({"debug"}), languages=c)),
            ("-pie", None, ANY),
        ]
        self.assertEqual(sorted(_options(found), key=str), sorted(expected, key=str))
        linker = next(fact for fact in found if isinstance(fact, CompilerOption) and fact.option == "-pie")
        self.assertTrue(linker.linking)

    def test_unset_and_cache(self) -> None:
        found = _listed(
            "set(CMAKE_CXX_STANDARD 20)",
            "unset(CMAKE_CXX_STANDARD)",
            "set(CMAKE_CXX_COMPILER_LAUNCHER ccache)",
            "set(CMAKE_CXX_COMPILER_LAUNCHER)",
            "set(CMAKE_CXX_EXTENSIONS OFF)",
            "if(MSVC)",
            "  unset(CMAKE_CXX_EXTENSIONS)",
            "endif()",
            'set(CMAKE_BUILD_TYPE Release CACHE STRING "")',
            "set(CMAKE_BUILD_TYPE Debug)",
            'set(LEVEL 2 CACHE STRING "level")',
            'set(EMPTY CACHE STRING "nothing yet")',
            "set(ENV{CC} gcc)",
            "set()",
            "unset()",
        )
        self.assertEqual(_settings(found, "CMAKE_CXX_STANDARD"), [])
        self.assertEqual(_settings(found, "CMAKE_CXX_COMPILER_LAUNCHER"), [])
        self.assertEqual(_settings(found, "CMAKE_CXX_EXTENSIONS"), [("OFF", NOT_MSVC, False)])
        self.assertEqual(_settings(found, "CMAKE_BUILD_TYPE"), [("Release", ANY, True)])
        self.assertEqual(_settings(found, "LEVEL"), [("2", ANY, True)])
        self.assertEqual(_settings(found, "EMPTY"), [("", ANY, True)])

    def test_a_function_sets_its_callers_variables_in_the_parent_scope(self) -> None:
        found = _listed(
            "set(CMAKE_CXX_STANDARD 20)",
            "function(choose)",
            "  set(CMAKE_CXX_EXTENSIONS OFF PARENT_SCOPE)",
            "  set(CMAKE_CXX_STANDARD 17)",
            "  unset(CMAKE_CXX_STANDARD PARENT_SCOPE)",
            "endfunction()",
            "choose()",
        )
        self.assertEqual(_settings(found, "CMAKE_CXX_EXTENSIONS"), [("OFF", ANY, False)])
        self.assertEqual(_settings(found, "CMAKE_CXX_STANDARD"), [])

    def test_a_value_unset_in_some_builds_may_be_set_when_configuring(self) -> None:
        found = _listed("if(MSVC)", "  set(LEVEL /W4)", "endif()", "add_compile_options(${LEVEL})")
        self.assertEqual(_options(found), [("/W4", None, MSVC), ("${LEVEL}", None, NOT_MSVC)])

    def test_compiler_checks_are_described(self) -> None:
        found = _listed(
            "check_cxx_compiler_flag(-fstack-protector-strong HAS_SSP)",
            "check_linker_flag(CXX -pie HAS_PIE)",
            "check_cxx_compiler_flag(-x)",
            "if(HAS_SSP AND HAS_PIE)",
            "  add_compile_options(-fstack-protector-strong)",
            "endif()",
        )
        requirements = ("the compiler accepts -fstack-protector-strong", "the linker accepts -pie")
        self.assertEqual(_options(found), [("-fstack-protector-strong", None, _requiring(*requirements))])

    def test_separated_arguments(self) -> None:
        found = _listed(
            'separate_arguments(FLAGS UNIX_COMMAND "-Wall -Wextra")',
            'set(MORE "-Wshadow -Wconversion")',
            "separate_arguments(MORE)",
            "separate_arguments()",
            "add_compile_options(${FLAGS} ${MORE})",
        )
        self.assertEqual([option for option, _, _ in _options(found)], ["-Wall", "-Wextra", "-Wshadow", "-Wconversion"])

    def test_find_program_finds_the_first_name(self) -> None:
        found = _listed(
            "find_program(TIDY NAMES clang-tidy clang-tidy-18)",
            "find_program(TIDY other)",
            "find_program(CPPCHECK cppcheck)",
            "find_program(NONE NAMES)",
            "find_program()",
            'set(CMAKE_CXX_CLANG_TIDY ${TIDY} "--quiet")',
            "set(CMAKE_CXX_CPPCHECK ${CPPCHECK})",
        )
        self.assertEqual(_settings(found, "NONE"), [])
        self.assertEqual(_settings(found, "CMAKE_CXX_CLANG_TIDY"), [("clang-tidy;--quiet", ANY, False)])
        self.assertEqual(_settings(found, "CMAKE_CXX_CPPCHECK"), [("cppcheck", ANY, False)])


class FunctionTests(unittest.TestCase):
    def test_a_function_runs_where_it_is_called(self) -> None:
        found = _listed(
            "function(warn target strict)",
            "  target_compile_options(${target} PRIVATE -Wall)",
            "  if(strict)",
            "    target_compile_options(${target} PRIVATE -Werror)",
            "  endif()",
            "  target_compile_options(${target} PRIVATE ${ARGN} ${ARGV0} ${ARGC})",
            "endfunction()",
            "function()",
            "endfunction()",
            "if(MSVC)",
            "else()",
            "  warn(app ${STRICT} -Wextra)",
            "endif()",
        )
        self.assertEqual(
            _options(found),
            [
                ("-Wall", "app", NOT_MSVC),
                ("-Werror", "app", _requiring("STRICT", compilers=NOT_MSVC.compilers)),
                ("-Wextra", "app", NOT_MSVC),
                ("app", "app", NOT_MSVC),
                ("3", "app", NOT_MSVC),
            ],
        )

    def test_a_macro_replaces_its_arguments(self) -> None:
        found = _listed(
            "macro(harden target global)",
            "  if(${global})",
            "    add_compile_options(-fcf-protection)",
            "  else()",
            "    target_compile_options(${target} PRIVATE -fcf-protection)",
            "  endif()",
            "endmacro()",
            "harden(lib ON)",
        )
        self.assertEqual(_options(found), [("-fcf-protection", None, ANY)])

    def test_a_function_nothing_calls_runs_as_if_called(self) -> None:
        files = {
            "cmake/Warnings.cmake": _lines("function(warnings target)", "  add_compile_options(-Wall)", "endfunction()")
        }
        expected = _requiring("cmake/Warnings.cmake is included", "warnings() is called")
        self.assertEqual(_options(_facts(files)), [("-Wall", None, expected)])

    def test_recursion_and_repeated_calls_are_cut_short(self) -> None:
        lines = (
            "function(again)",
            "  add_compile_options(-Wall)",
            "  again()",
            "endfunction()",
            "again()",
            "function(once target flag)",
            "  target_compile_options(${target} PRIVATE ${flag})",
            "endfunction()",
            # A call with the same arguments sets the same again: not followed.
            "once(t1 -g)",
            "once(t1 -g)",
            "once(t2 -O2)",
            "once(t3 -O3)",
        )
        expected = [("-Wall", None, ANY), ("-g", "t1", ANY), ("-O2", "t2", ANY)]
        with mock.patch.object(evaluation, "MOST_CALLS", 2):
            self.assertEqual(_options(_listed(*lines)), expected)

    def test_a_quoted_argument_is_one_whatever_value_it_takes(self) -> None:
        found = _listed(
            "if(MSVC)",
            "  set(FLAGS /O2)",
            "else()",
            "  set(FLAGS -O2)",
            "endif()",
            "function(build target flags extra)",
            "  target_compile_options(${target} PRIVATE ${extra})",
            "endfunction()",
            'build(app "${FLAGS}" -g)',
        )
        self.assertEqual(_options(found), [("-g", "app", ANY)])

    def test_parsed_arguments(self) -> None:
        found = _listed(
            "function(configure)",
            '  cmake_parse_arguments(ARG "GLOBAL" "TARGET" "OPTIONS" ${ARGN})',
            "  if(ARG_GLOBAL)",
            "    add_compile_options(${ARG_OPTIONS})",
            "  endif()",
            "  target_compile_options(${ARG_TARGET} PRIVATE ${ARG_UNPARSED_ARGUMENTS})",
            "endfunction()",
            "function(by_argv)",
            '  cmake_parse_arguments(PARSE_ARGV 0 ARG "" "TARGET" "")',
            "  target_compile_options(${ARG_TARGET} PRIVATE -g)",
            "endfunction()",
            "configure(GLOBAL stray TARGET app OPTIONS -Wall -Wextra)",
            "configure(TARGET lib)",
            "by_argv(TARGET tool)",
            "cmake_parse_arguments(X)",
        )
        self.assertEqual(
            _options(found),
            [
                ("-Wall", None, ANY),
                ("-Wextra", None, ANY),
                ("stray", "app", ANY),
                ("${ARG_UNPARSED_ARGUMENTS}", "lib", ANY),
                ("-g", "tool", ANY),
            ],
        )


class FileTests(unittest.TestCase):
    def test_includes_and_subdirectories_are_followed(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(app)",
                "list(APPEND CMAKE_MODULE_PATH ${PROJECT_SOURCE_DIR}/cmake)",
                "include(Warnings)",
                "include(Warnings)",
                "include(cmake/Other.cmake)",
                "include(Missing)",
                "include()",
                "set(CMAKE_CXX_STANDARD 20)",
                "add_subdirectory(src)",
                "add_subdirectory(missing)",
                "add_subdirectory()",
                "project()",
            ),
            "cmake/Warnings.cmake": _lines("include_guard()", "add_compile_options(-Wall)"),
            "cmake/Other.cmake": _lines("add_compile_options(-Wextra ${CMAKE_CURRENT_LIST_DIR})"),
            "src/CMakeLists.txt": _lines(
                "project(sub)",
                "if(PROJECT_IS_TOP_LEVEL)",
                "  add_compile_options(-top)",
                "endif()",
                "set(CMAKE_CXX_STANDARD 17)",
            ),
        }
        found = _facts(files)
        self.assertEqual(_options(found), [("-Wall", None, ANY), ("-Wextra", None, ANY), ("cmake", None, ANY)])
        self.assertEqual(_settings(found, "CMAKE_CXX_STANDARD"), [("17", ANY, False), ("20", ANY, False)])

    def test_a_projects_own_is_top_level_variable_says_whether_it_is_the_top_project(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(top)",
                "if(top_IS_TOP_LEVEL)",
                "  add_compile_options(-top)",
                "endif()",
                "add_subdirectory(src)",
            ),
            "src/CMakeLists.txt": _lines(
                "project(sub)", "if(sub_IS_TOP_LEVEL)", "  add_compile_options(-sub)", "endif()"
            ),
        }
        self.assertEqual([option for option, _, _ in _options(_facts(files))], ["-top"])

    def test_files_nothing_reaches(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(top)", "if(PROJECT_IS_TOP_LEVEL)", "  add_compile_options(-top)", "endif()"
            ),
            "examples/CMakeLists.txt": _lines("add_compile_options(-example)"),
            "cmake/Unused.cmake": _lines("add_compile_options(-unused)"),
        }
        unused = _requiring("cmake/Unused.cmake is included")
        self.assertEqual(
            _options(_facts(files)), [("-top", None, ANY), ("-example", None, ANY), ("-unused", None, unused)]
        )

    def test_an_uncalled_function_s_body_counts_where_it_is_called_from_its_own_file(self) -> None:
        """Read in a root scope of its folder; a subdirectory's list file is its own."""
        files = {
            "CMakeLists.txt": _lines("project(x)", "include(cmake/h.cmake)", "add_subdirectory(sub)"),
            "cmake/h.cmake": _lines(
                "function(f)",
                "  add_compile_options(-I${CMAKE_SOURCE_DIR} -F${CMAKE_CURRENT_LIST_FILE})",
                "endfunction()",
            ),
            "sub/CMakeLists.txt": "add_compile_options(-S${CMAKE_CURRENT_LIST_FILE})\n",
        }
        options = [
            (fact.option, str(fact.origin), fact.applies) for fact in _facts(files) if isinstance(fact, CompilerOption)
        ]
        called = _requiring("f() is called")
        at = "cmake/h.cmake:2:3 (add_compile_options)"
        expected = [
            ("-Ssub/CMakeLists.txt", "sub/CMakeLists.txt:1:1 (add_compile_options)", ANY),
            ("-Icmake", at, called),
            ("-Fcmake/h.cmake", at, called),
        ]
        self.assertEqual(options, expected)

    def test_lists_no_other_reaches_are_read_outermost_first(self) -> None:
        """`A` sorts before `CMakeLists.txt`: read first, it would count for every build, not only where its parent
        adds it."""
        files = {
            "a/CMakeLists.txt": _lines("if(WIN32)", "  add_subdirectory(A)", "endif()"),
            "a/A/CMakeLists.txt": "add_compile_options(-x)\n",
        }
        self.assertEqual(_options(_facts(files)), [("-x", None, Applies(platforms=frozenset({"windows"})))])

    def test_each_file_a_variable_names_is_included_in_the_builds_it_names_it_in(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(x)",
                "if(WIN32)",
                "  if(MSVC)",
                "    set(M a.cmake)",
                "  else()",
                "    set(M b.cmake)",
                "  endif()",
                "  include(${M})",
                "endif()",
            ),
            "a.cmake": "add_compile_options(-a)\n",
            "b.cmake": "add_compile_options(-b)\n",
        }
        windows = frozenset({"windows"})
        expected = [("-a", None, replace(MSVC, platforms=windows)), ("-b", None, replace(NOT_MSVC, platforms=windows))]
        self.assertEqual(_options(_facts(files)), expected)

    def test_each_folder_a_variable_names_is_added_in_the_builds_it_names_it_in(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(x)", "if(MSVC)", "  set(D a)", "else()", "  set(D b)", "endif()", "add_subdirectory(${D})"
            ),
            "a/CMakeLists.txt": "add_compile_options(-a)\n",
            "b/CMakeLists.txt": "add_compile_options(-b)\n",
        }
        self.assertEqual(_options(_facts(files)), [("-a", None, MSVC), ("-b", None, NOT_MSVC)])

    def test_a_file_nested_past_the_limit_is_noted_where_it_goes_past(self) -> None:
        """A limit hit reads the project in part: a note, as autotools' are (#852)."""
        files = {"CMakeLists.txt": _lines("project(x)", "include(a.cmake)"), "a.cmake": _lines("  include(b.cmake)")}
        files["b.cmake"] = "add_compile_options(-b)\n"
        with mock.patch.object(evaluation, "CMAKE_NESTING", replace(CMAKE_NESTING, most=1)):
            found = _facts(files)
        self.assertEqual([str(fact.origin) for fact in found if isinstance(fact, PartlyRead)], ["a.cmake:1:3"])
        self.assertEqual([fact for fact in found if isinstance(fact, Unknown)], [])

    def test_an_include_a_subdirectory_or_a_call_past_the_limit_is_noted_where_it_is(self) -> None:
        """Each in a file of its own: a file keeps its first note."""
        files = {
            "CMakeLists.txt": _lines(
                "project(x)",
                "function(g)",
                "endfunction()",
                "g()",
                "include(a.cmake)",
                "include(c.cmake)",
                "include(d.cmake)",
            ),
            "a.cmake": "  include(b.cmake)\n",
            "b.cmake": "",
            "c.cmake": "add_subdirectory(sub)\n",
            "sub/CMakeLists.txt": "",
            "d.cmake": "g()\n",
        }
        with mock.patch.object(evaluation, "CMAKE_NESTING", replace(CMAKE_NESTING, most=1)):
            found = _facts(files)
        notes = [(str(fact.origin), fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        deep = "calls, includes or subdirectories nest more than 1 levels deep"
        self.assertEqual(
            notes,
            [
                (f"{path}:1:{column}", f"the CMake file {path}", deep)
                for path, column in (("a.cmake", 3), ("c.cmake", 1), ("d.cmake", 1))
            ],
        )

    def test_a_recursive_function_or_macro_runs_once_its_macro_body_where_it_is_written(self) -> None:
        """A call to a function or macro already running is not followed, whatever its arguments; a macro's commands
        are in its own file. Within a few commands: a skipped call still counts as a call, so the function is not
        evaluated again as one nothing calls."""
        files = {
            "CMakeLists.txt": _lines(
                "project(x)",
                "function(f n)",
                "  add_compile_options(-f${n})",
                "  f(${n}x)",
                "endfunction()",
                "include(cmake/m.cmake)",
                "f(a)",
                "m(a)",
            ),
            "cmake/m.cmake": _lines("macro(m n)", "  add_compile_options(-m${n})", "  m(${n}x)", "endmacro()"),
        }
        with mock.patch.object(evaluation, "MOST_COMMANDS", 50):
            found = _facts(files)
        options = [(fact.option, str(fact.origin)) for fact in found if isinstance(fact, CompilerOption)]
        written = "(add_compile_options)"
        self.assertEqual(options, [("-fa", f"CMakeLists.txt:3:3 {written}"), ("-ma", f"cmake/m.cmake:2:3 {written}")])
        self.assertEqual([fact for fact in found if isinstance(fact, PartlyRead)], [])

    def test_a_function_a_macro_calls_sees_none_of_the_macro_s_arguments(self) -> None:
        found = _listed(
            "function(uses)",
            "  add_compile_options(-u${flag})",
            "endfunction()",
            "macro(calls flag)",
            "  uses()",
            "endmacro()",
            "calls(x)",
        )
        self.assertEqual([fact.option for fact in found if isinstance(fact, CompilerOption)], ["-u${flag}"])

    def test_an_included_file_has_its_own_list_file_and_the_includer_s_come_back_after(self) -> None:
        listed = "add_compile_options(-{d}${{CMAKE_CURRENT_LIST_DIR}} -{f}${{CMAKE_CURRENT_LIST_FILE}})"
        files = {
            "CMakeLists.txt": _lines(
                "project(x)", "include(local.cmake)", "include(cmake/more.cmake)", listed.format(d="D", f="F")
            ),
            "local.cmake": listed.format(d="l", f="L") + "\n",
            "cmake/more.cmake": listed.format(d="m", f="M") + "\n",
        }
        options = [fact.option for fact in _facts(files) if isinstance(fact, CompilerOption)]
        self.assertEqual(options, ["-l.", "-Llocal.cmake", "-mcmake", "-Mcmake/more.cmake", "-D.", "-FCMakeLists.txt"])

    def test_an_include_or_subdirectory_holds_in_the_builds_of_its_block_and_its_name(self) -> None:
        """`include(${M})` inside `if(WIN32)`, `M` set under `if(MSVC)`: a.cmake is read for MSVC on Windows."""
        files = {
            "CMakeLists.txt": _lines(
                "project(x)",
                "if(MSVC)",
                "  set(M a.cmake)",
                "  set(D a)",
                "endif()",
                "if(WIN32)",
                "  include(${M})",
                "endif()",
                "add_subdirectory(${D})",
            ),
            "a.cmake": "add_compile_options(-included)\n",
            "a/CMakeLists.txt": "add_compile_options(-added)\n",
        }
        options = {fact.option: fact.applies for fact in _facts(files) if isinstance(fact, CompilerOption)}
        self.assertEqual(options, {"-included": replace(MSVC, platforms=frozenset({"windows"})), "-added": MSVC})

    def test_lists_nested_too_deeply_to_evaluate_are_noted_where_it_stops(self) -> None:
        """Python's nesting stops the evaluation in deep.cmake's first command (raised here: mutation testing raises
        the recursion limit, so no real depth is sure to reach it)."""
        files = {"CMakeLists.txt": "project(x)\ninclude(deep.cmake)\n", "deep.cmake": "add_compile_options(-deep)\n"}
        with mock.patch.object(evaluation, "step", side_effect=[None, None, RecursionError()]):
            found = _facts(files)
        notes = [(fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, [("the CMake file deep.cmake", "nested too deeply to read")])

    def test_includes_that_would_never_end(self) -> None:
        files = {
            "CMakeLists.txt": _lines("include(a.cmake)"),
            "a.cmake": _lines("add_compile_options(-a)", "include(a.cmake)"),
        }
        self.assertEqual(_options(_facts(files)), [("-a", None, ANY)])

    def test_what_cannot_be_evaluated_is_unknown(self) -> None:
        unknowns = [
            (fact.subject, fact.reason, str(fact.origin))
            for fact in _listed("set(A 1)", "if(A)")
            if isinstance(fact, Unknown)
        ]
        reason = "line 2: if() is never closed with endif()"
        self.assertEqual(unknowns, [("the CMake file CMakeLists.txt", reason, "CMakeLists.txt:2")])
        with mock.patch.object(evaluation, "MOST_COMMANDS", 3):
            [note] = (fact for fact in _listed(*["set(A 1)"] * 5) if isinstance(fact, PartlyRead))
            # At the limit, every command is evaluated (upstream #303).
            self.assertEqual([fact for fact in _listed(*["set(A 1)"] * 3) if isinstance(fact, PartlyRead)], [])
        self.assertEqual((str(note.origin), note.reason), ("CMakeLists.txt", "evaluation stopped after 3 commands"))


PROPERTIES = (
    'set_target_properties(app lib PROPERTIES CXX_EXTENSIONS OFF COMPILE_OPTIONS "-Wall;-Wextra")',
    "set_target_properties(app)",
    "set_property(TARGET app APPEND PROPERTY COMPILE_WARNING_AS_ERROR ON)",
    "set_property(DIRECTORY PROPERTY COMPILE_OPTIONS -Wshadow)",
    "set_property(GLOBAL PROPERTY CUSTOM x)",
    "set_property(TARGET app PROPERTY)",
    "set_property(SOURCE a.cpp PROPERTY COMPILE_OPTIONS -O0)",
    # A last name with no value sets nothing.
    "set_target_properties(app PROPERTIES CXX_STANDARD 17 ORPHAN)",
)
PROPERTY_OPTIONS = [
    ("-Wall", "app", ANY),
    ("-Wextra", "app", ANY),
    ("-Wall", "lib", ANY),
    ("-Wextra", "lib", ANY),
    # COMPILE_WARNING_AS_ERROR passes each compiler its flag.
    ("-Werror", "app", Applies(compilers=frozenset({"gcc", "clang", "appleclang", "intel", "flang", "emscripten"}))),
    ("/WX", "app", MSVC),
    ("-Wshadow", None, ANY),
]


class CommandTests(unittest.TestCase):
    def test_a_use_is_cmake_s_in_the_builds_its_condition_allows(self) -> None:
        found = _listed("if(WIN32 OR APPLE)", "  find_package(Threads)", "endif()")
        uses = [(use.build_system, use.kind, use.name, use.applies) for use in found if isinstance(use, BuildUse)]
        self.assertEqual(uses, [("CMake", "package", "Threads", Applies(platforms=frozenset({"macos", "windows"})))])

    def test_options_definitions_and_link_options(self) -> None:
        found = _listed(
            "add_compile_definitions(_FORTIFY_SOURCE=2 -DNDEBUG)",
            'add_definitions("-DA -DB")',
            "target_compile_definitions(app PUBLIC X)",
            "target_link_options(app PRIVATE -pie)",
            "add_link_options(-z)",
            "target_link_libraries(app PRIVATE fmt -fsanitize=address)",
            "target_compile_options()",
            "target_link_libraries()",
            "target_compile_options(app BEFORE INTERFACE $<$<CXX_COMPILER_ID:MSVC>:/W4;/WX>)",
        )
        self.assertEqual(
            _options(found),
            [
                ("-D_FORTIFY_SOURCE=2", None, ANY),
                ("-DNDEBUG", None, ANY),
                ("-DA", None, ANY),
                ("-DB", None, ANY),
                ("-DX", "app", ANY),
                ("-pie", "app", ANY),
                ("-z", None, ANY),
                ("-fsanitize=address", "app", ANY),
                ("/W4", "app", MSVC),
                ("/WX", "app", MSVC),
            ],
        )

    def test_properties(self) -> None:
        found = _listed(*PROPERTIES)
        self.assertEqual(_options(found), PROPERTY_OPTIONS)
        settings = [(fact.name, fact.target, fact.value) for fact in found if isinstance(fact, BuildSetting)]
        self.assertEqual(
            settings,
            [
                ("CXX_EXTENSIONS", "app", "OFF"),
                ("CXX_EXTENSIONS", "lib", "OFF"),
                ("COMPILE_WARNING_AS_ERROR", "app", "ON"),
                ("CXX_STANDARD", "app", "17"),
            ],
        )

    def test_testing_guards_and_dependencies_are_placed_at_their_invocation(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(x)", "enable_testing()", "  FetchContent_Declare(x)", "if(PROJECT_IS_TOP_LEVEL)", "endif()"
            )
        }
        found = [
            (type(fact).__name__, str(fact.origin))
            for fact in _facts(files)
            if isinstance(fact, Declared)
            or (isinstance(fact, Setting) and (fact.tool == "CTest" or fact.key == "guard"))
        ]
        self.assertEqual(
            found,
            [
                ("Setting", "CMakeLists.txt:2:1 (enable_testing)"),
                ("Declared", "CMakeLists.txt:3:3 (fetchcontent_declare)"),
                ("Setting", "CMakeLists.txt:4:1 (if)"),
            ],
        )

    def test_tests_and_dependencies(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "enable_testing()", "add_test(NAME a COMMAND a)", "include(cmake/CPM.cmake)", "CPMAddPackage(x)"
            ),
            "test/CMakeLists.txt": _lines(
                "include(CTest)", "gtest_discover_tests(t)", "FetchContent_Declare(x)", "option(A)"
            ),
        }
        found = [
            (type(fact).__name__, fact.origin.path, fact.value if isinstance(fact, Setting) else fact.manager)
            for fact in _facts(files)
            if isinstance(fact, (Setting, Declared))
        ]
        self.assertEqual(
            found,
            [
                ("Setting", "CMakeLists.txt", True),
                ("Setting", "CMakeLists.txt", "add_test"),
                ("Setting", "CMakeLists.txt", ("a", "a")),
                ("Declared", "CMakeLists.txt", "CPM"),  # include(cmake/CPM.cmake)
                ("Declared", "CMakeLists.txt", "CPM"),  # CPMAddPackage(x), on its own line
                ("Setting", "test/CMakeLists.txt", True),
                ("Setting", "test/CMakeLists.txt", "gtest_discover_tests"),
                ("Declared", "test/CMakeLists.txt", "FetchContent"),
            ],
        )

    def test_add_test_without_arguments_records_nothing(self) -> None:
        found = _listed("add_test()", "add_test(NAME)")
        self.assertEqual([fact for fact in found if isinstance(fact, Setting) and fact.key == "test"], [])

    def test_add_test_records_name_and_command(self) -> None:
        found = _listed(
            "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)",
            "add_test(old_style old_tool --flag)",
            "gtest_discover_tests(t)",
        )
        tests = [fact.value for fact in found if isinstance(fact, Setting) and fact.key == "test"]
        self.assertEqual(
            tests, [("fuzz_tester_run", "fuzz_tester", "-max_total_time=10"), ("old_style", "old_tool", "--flag")]
        )


def _preset_settings(*files: tuple[str, object]) -> list[tuple[object, str, str, frozenset[str] | None]]:
    facts = preset_facts({path: json.dumps(content) for path, content in files})
    found = (fact for fact in facts if isinstance(fact, BuildSetting))
    return [(fact.origin.at[1], fact.name, fact.value, fact.applies.platforms) for fact in found]


def _preset_condition(condition: object) -> list[Applies]:
    presets = {"configurePresets": [{"name": "p", "condition": condition, "cacheVariables": {"A": "1"}}]}
    facts = preset_facts({"CMakePresets.json": json.dumps(presets)})
    return [fact.applies for fact in facts if isinstance(fact, BuildSetting)]


def _preset(*requirements: str, platforms: frozenset[str] | None = None) -> Applies:
    return Applies(platforms=platforms, requires=frozenset({"configured with the p preset", *requirements}))


PRESETS = {
    "configurePresets": [
        {"name": "base", "hidden": True, "cacheVariables": {"CMAKE_CXX_FLAGS": "-Wall", "A": True, "B": "x"}},
        {"name": "ci", "inherits": "base", "cacheVariables": {"B": None, "C": {"type": "BOOL", "value": False}}},
        {"name": "win", "inherits": ["ci", "missing"], "condition": {"type": "equals", "lhs": HOST, "rhs": "Windows"}},
        {"name": "loop", "inherits": "loop", "cacheVariables": "not a table"},
        {"name": "odd", "inherits": 3},
        {"name": 3},
    ]
}


def _reaches(found: tuple[Fact, ...], option: str) -> frozenset[str] | None:
    """The targets the options spelled `option` reach, together; None when not worked out."""
    reached = [fact.reaches for fact in found if isinstance(fact, CompilerOption) and fact.option == option]
    return None if None in reached else frozenset().union(*(each for each in reached if each is not None))


# cmake_template's layout: warnings on an INTERFACE target set by a function, linked through its alias.
TEMPLATE = {
    "CMakeLists.txt": _lines(
        "project(myproject LANGUAGES CXX)",
        "include(cmake/CompilerWarnings.cmake)",
        "add_library(myproject_warnings INTERFACE)",
        "myproject_set_project_warnings(myproject_warnings)",
        "add_library(myproject::myproject_warnings ALIAS myproject_warnings)",
        "add_library(unused_warnings INTERFACE)",
        "target_compile_options(unused_warnings INTERFACE -Wconversion)",
        "add_subdirectory(src)",
        "add_compile_options(-Wshadow)",
        "add_subdirectory(test)",
    ),
    "cmake/CompilerWarnings.cmake": _lines(
        "function(myproject_set_project_warnings project_name)",
        "  target_compile_options(${project_name} INTERFACE $<$<COMPILE_LANGUAGE:CXX>:-Wall;-Wextra>)",
        "endfunction()",
    ),
    "src/CMakeLists.txt": _lines(
        "add_library(sample_library sample_library.cpp)",
        "target_link_libraries(sample_library PRIVATE myproject::myproject_warnings)",
        "target_compile_options(sample_library PRIVATE -Wpedantic PUBLIC -Wundef)",
    ),
    "test/CMakeLists.txt": _lines(
        "add_executable(tests tests.cpp)",
        "target_link_libraries(tests PRIVATE myproject::myproject_warnings sample_library)",
    ),
}


class BuiltTargetTests(unittest.TestCase):
    """#717: a target keeps the switches it is defined under, and whether its sources are all it compiles."""

    def _targets(self, found: tuple[Fact, ...]) -> dict[str, BuildTarget]:
        return {fact.name: fact for fact in found if isinstance(fact, BuildTarget)}

    def test_a_target_keeps_the_switches_it_is_defined_under(self) -> None:
        found = self._targets(
            _facts(
                {
                    "CMakeLists.txt": _lines(
                        "add_library(demo src/demo.cpp)",
                        'option(DEMO_BUILD_EXAMPLES "Build the examples" OFF)',
                        "if(DEMO_BUILD_EXAMPLES)",
                        "  add_subdirectory(examples)",
                        "else()",
                        "  add_executable(plain plain.cpp)",
                        "endif()",
                    ),
                    "examples/CMakeLists.txt": "add_executable(used used.cpp)\n",
                }
            )
        )
        self.assertEqual(
            {name: target.requires for name, target in found.items()},
            {
                "demo": (frozenset(),),
                "used": (frozenset({"DEMO_BUILD_EXAMPLES"}),),
                "plain": (frozenset({"NOT DEMO_BUILD_EXAMPLES"}),),
            },
        )

    def test_a_target_keeps_the_projects_that_define_it(self) -> None:
        """`roots`: the folders of the top-level CMakeLists.txt files evaluation reaches it from."""
        found = self._targets(
            _facts(
                {
                    "CMakeLists.txt": _lines(
                        "add_library(demo d.cpp)", "add_subdirectory(shared)", "add_subdirectory(src)"
                    ),
                    "src/CMakeLists.txt": "add_library(inner inner.cpp)\n",
                    "shared/CMakeLists.txt": "add_library(shared shared.cpp)\n",
                    "examples/CMakeLists.txt": "add_executable(used used.cpp)\nadd_subdirectory(../shared shared)\n",
                }
            )
        )
        self.assertEqual(
            {name: target.roots for name, target in found.items()},
            {"demo": (".",), "inner": (".",), "shared": (".", "examples"), "used": ("examples",)},
        )

    def test_a_target_keeps_the_sources_only_some_platforms_build(self) -> None:
        """#694: a source added under a platform condition, with the platforms that build it; one any platform
        builds is not kept."""
        found = self._targets(
            _listed(
                "add_executable(x main.cpp)",
                "if(WIN32)",
                "  target_sources(x PRIVATE win.cpp)",
                "elseif(UNIX)",
                "  target_sources(x PRIVATE posix.cpp main.cpp)",
                "endif()",
                "if(APPLE)",
                "  add_library(mac mac.cpp)",
                "endif()",
            )
        )
        not_windows = frozenset(DIMENSIONS["platforms"]) - {"windows"}
        self.assertEqual(found["x"].platform_sources, (("win.cpp", frozenset({"windows"})), ("posix.cpp", not_windows)))
        self.assertEqual(found["mac"].platform_sources, (("mac.cpp", frozenset({"macos"})),))

    def test_a_platform_guard_is_no_switch(self) -> None:
        found = self._targets(
            _listed("if(WIN32)", "  add_library(x win.cpp)", "elseif(APPLE)", "  add_library(x mac.cpp)", "endif()")
        )
        self.assertEqual(found["x"].requires, (frozenset(),))

    def test_a_target_defined_on_both_sides_of_a_switch_needs_either(self) -> None:
        found = self._targets(
            _listed("if(FAST)", "  add_library(x fast.cpp)", "else()", "  add_library(x slow.cpp)", "endif()")
        )
        self.assertEqual(found["x"].requires, (frozenset({"FAST"}), frozenset({"NOT FAST"})))
        self.assertEqual(found["x"].sources, ("fast.cpp", "slow.cpp"))
        self.assertEqual(found["x"].roots, (".",))

    # A target, how it is defined, and those of its source entries that name no file.
    ENTRIES = (
        ("globbed", "file(GLOB SOURCES src/*.cpp)\nadd_library(globbed ${SOURCES})", ("${SOURCES}",)),
        ("partly", "add_library(partly a.cpp ${MORE} ${MORE})", ("${MORE}",)),
        ("generated", "add_library(generated b.cpp $<TARGET_OBJECTS:objects>)", ("$<TARGET_OBJECTS:objects>",)),
        ("listed", "set(LISTED c.cpp d.cpp)\nadd_library(listed ${LISTED})", ()),
        ("tool", "add_executable(tool WIN32 e.cpp)", ()),
        ("later", "add_library(later f.cpp)\ntarget_sources(later PRIVATE ${EXTRA} h.cpp)", ("${EXTRA}",)),
        ("added", "add_library(added)\ntarget_sources(added PRIVATE g.cpp)", ()),
        ("empty", "add_library(empty)", ()),
        ("fetched", "add_library(fetched ${dep_SOURCE_DIR}/dep.cpp ${CMAKE_CURRENT_BINARY_DIR}/made.cpp)", ()),
        ("numbered", "add_library(numbered src/part_${NUMBER}.cpp)", ("src/part_${NUMBER}.cpp",)),
    )

    def test_a_target_says_which_of_its_source_entries_name_no_file(self) -> None:
        """An entry whose file name is literal can only be a file of that name, wherever a variable puts it."""
        found = self._targets(_listed(*(definition for _name, definition, _unread in self.ENTRIES)))
        unread = {name: target.unread for name, target in found.items()}
        self.assertEqual(unread, {name: entries for name, _definition, entries in self.ENTRIES})
        self.assertEqual(found["listed"].sources, ("c.cpp", "d.cpp"))
        self.assertEqual(found["empty"].sources, ())

    def test_a_source_listed_twice_is_one_source(self) -> None:
        found = self._targets(_listed("add_library(x a.cpp b.cpp)", "target_sources(x PRIVATE a.cpp c.cpp)"))
        self.assertEqual(found["x"].sources, ("a.cpp", "b.cpp", "c.cpp"))

    def test_an_interface_library_compiles_nothing_whatever_it_lists(self) -> None:
        found = self._targets(
            _listed("add_library(headers INTERFACE include/h.hpp)", "add_library(plain)", "add_library(real r.cpp)")
        )
        self.assertEqual(sorted(found), ["plain", "real"])

    def test_a_python_module_is_a_target_of_its_sources(self) -> None:
        found = _listed(
            "pybind11_add_module(fast MODULE fast.cpp more.cpp)",
            "nanobind_add_module(quick quick.cpp NB_STATIC other.cpp)",
            "pybind11_add_module(${UNSET_NAME} unnamed.cpp)",
            "pybind11_add_module()",
        )
        targets = self._targets(found)
        self.assertEqual(
            {name: target.sources for name, target in targets.items()},
            {"fast": ("fast.cpp", "more.cpp"), "quick": ("quick.cpp", "other.cpp")},
        )
        modules = [fact.module for fact in found if isinstance(fact, NativeModule)]
        self.assertEqual(modules, ["fast", "quick", None, None])


class DirectoryVariableTests(unittest.TestCase):
    """CMake's directory variables hold absolute paths: a path that starts with one is read from the project's root,
    not joined to the folder of the file naming it (#784)."""

    def test_a_source_named_through_a_directory_variable_is_read_from_the_root(self) -> None:
        files = {
            "CMakeLists.txt": _lines("project(p C CXX)", "add_subdirectory(sub)"),
            "sub/CMakeLists.txt": _lines(
                "add_library(lib ${CMAKE_CURRENT_SOURCE_DIR}/a.cpp ${CMAKE_CURRENT_LIST_DIR}/b.cpp local.cpp)",
                "add_executable(t ${PROJECT_SOURCE_DIR}/tst/a.c ${CMAKE_SOURCE_DIR}/tst/b.c ${p_SOURCE_DIR}/tst/c.c)",
                "add_executable(outside /usr/src/x.cpp ${CMAKE_SOURCE_DIR}/../y.cpp)",
            ),
        }
        sources = {fact.name: fact.sources for fact in _facts(files) if isinstance(fact, BuildTarget)}
        self.assertEqual(sources["lib"], ("sub/a.cpp", "sub/b.cpp", "sub/local.cpp"))
        self.assertEqual(sources["t"], ("tst/a.c", "tst/b.c", "tst/c.c"))
        self.assertEqual(sources["outside"], ("/usr/src/x.cpp", "../y.cpp"))

    def test_a_file_or_folder_named_through_a_directory_variable_is_read_from_the_root(self) -> None:
        """Each is evaluated where it is named: what it sets reaches the file naming it, and the reverse."""
        files = {
            "CMakeLists.txt": _lines("project(p CXX)", "add_subdirectory(sub)"),
            "sub/CMakeLists.txt": _lines(
                "include(${CMAKE_CURRENT_LIST_DIR}/flags.cmake)",
                "list(APPEND CMAKE_MODULE_PATH ${CMAKE_CURRENT_SOURCE_DIR}/cmake)",
                "include(Mod)",
                "set(INNER -Winner)",
                "add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/inner)",
                "add_compile_options(${FLAGS} ${MOD})",
            ),
            "sub/flags.cmake": _lines("set(FLAGS -Wflags)"),
            "sub/cmake/Mod.cmake": _lines("set(MOD -Wmod)"),
            "sub/inner/CMakeLists.txt": _lines("add_compile_options(${INNER})"),
        }
        options = [option for option, _, _ in _options(_facts(files))]
        self.assertEqual(sorted(options), ["-Wflags", "-Winner", "-Wmod"])

    def test_a_generator_expression_or_keyword_among_the_sources_is_no_source(self) -> None:
        """Also within one quoted list: `"$<TARGET_OBJECTS:p>;b.cpp"` keeps b.cpp."""
        listed = _listed(
            "project(p CXX)", 'add_library(lib STATIC $<TARGET_OBJECTS:o> a.cpp "$<TARGET_OBJECTS:p>;b.cpp")'
        )
        self.assertEqual([fact.sources for fact in listed if isinstance(fact, BuildTarget)], [("a.cpp", "b.cpp")])

    def test_project_says_whether_it_is_the_top_level_where_it_is_set(self) -> None:
        """A whole value takes the origin of the `project()` setting it; `-${name_IS_TOP_LEVEL}` is the command's."""
        files = {
            "CMakeLists.txt": _lines(
                "project(p CXX)",
                "add_compile_options(${PROJECT_IS_TOP_LEVEL} -${p_IS_TOP_LEVEL})",
                "add_subdirectory(s)",
            ),
            "s/CMakeLists.txt": _lines(
                "project(s CXX)", "add_compile_options(${PROJECT_IS_TOP_LEVEL} -${s_IS_TOP_LEVEL})"
            ),
        }
        options = [(fact.option, fact.origin) for fact in _facts(files) if isinstance(fact, CompilerOption)]
        root, inner = _At("CMakeLists.txt", "project", 1), _At("s/CMakeLists.txt", "project", 1)
        expected = [("ON", root), ("-ON", _At("CMakeLists.txt", "add_compile_options", 2))]
        expected += [("OFF", inner), ("-OFF", _At("s/CMakeLists.txt", "add_compile_options", 2))]
        self.assertEqual(options, expected)

    def test_cmake_s_own_programs_are_named_as_it_names_them(self) -> None:
        listed = "add_custom_target(t COMMAND ${CMAKE_CTEST_COMMAND} COMMAND ${CMAKE_CPACK_COMMAND})"
        files = {"CMakeLists.txt": _lines(listed), **github_job("build", "cmake --build build --target t")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual([fact.argv for fact in facts.of(Command) if fact.via], [("ctest",), ("cpack",)])

    def test_a_directory_variable_in_a_setting_reads_as_a_path_from_the_root(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(p CXX)", "add_compile_options(-I${CMAKE_SOURCE_DIR})", "add_subdirectory(sub)"
            ),
            "sub/CMakeLists.txt": _lines("add_compile_options(-I${CMAKE_CURRENT_SOURCE_DIR}/include)"),
        }
        self.assertEqual([option for option, _, _ in _options(_facts(files))], ["-I.", "-Isub/include"])


class ScopeTests(unittest.TestCase):
    """Each option reaches the targets the build applies it to (docs/reading.md, 2026-12-11)."""

    def test_an_interface_target_s_options_reach_the_targets_linking_it_through_its_alias(self) -> None:
        found = _facts(TEMPLATE)
        self.assertEqual(_reaches(found, "-Wall"), {"sample_library", "tests"})
        targets = {fact.name: fact.sources for fact in found if isinstance(fact, BuildTarget)}
        self.assertEqual(targets, {"sample_library": ("src/sample_library.cpp",), "tests": ("test/tests.cpp",)})

    def test_an_interface_target_nothing_links_reaches_nothing(self) -> None:
        self.assertEqual(_reaches(_facts(TEMPLATE), "-Wconversion"), frozenset())

    def test_a_directory_s_options_reach_only_targets_defined_after_them_at_or_below(self) -> None:
        self.assertEqual(_reaches(_facts(TEMPLATE), "-Wshadow"), {"tests"})

    def test_private_options_stay_on_their_target_and_public_ones_go_one_link_further(self) -> None:
        found = _facts(TEMPLATE)
        self.assertEqual(_reaches(found, "-Wpedantic"), {"sample_library"})
        self.assertEqual(_reaches(found, "-Wundef"), {"sample_library", "tests"})

    def test_an_interface_passes_on_over_public_links_only(self) -> None:
        found = _listed(
            "add_library(flags INTERFACE)",
            "target_compile_options(flags INTERFACE -Wall)",
            "add_library(public_user a.c)",
            "target_link_libraries(public_user PUBLIC flags)",
            "add_library(private_user b.c)",
            "target_link_libraries(private_user PRIVATE flags)",
            "add_executable(app main.c)",
            "target_link_libraries(app public_user private_user)",
        )
        self.assertEqual(_reaches(found, "-Wall"), {"public_user", "private_user", "app"})
        found = _listed(
            "add_library(flags INTERFACE)",
            "target_compile_options(flags INTERFACE -Wall)",
            "add_library(user b.c)",
            "target_link_libraries(user PRIVATE flags)",
            "add_executable(app main.c)",
            "target_link_libraries(app PRIVATE user)",
        )
        self.assertEqual(_reaches(found, "-Wall"), {"user"})

    def test_flags_variables_and_link_libraries_reach_the_directory_s_targets(self) -> None:
        found = _listed(
            "add_executable(early early.c)",
            "add_library(flags INTERFACE)",
            "target_compile_options(flags INTERFACE -Wextra)",
            "link_libraries(flags)",
            "add_executable(late late.c)",
            'set(CMAKE_C_FLAGS "-Wall")',
        )
        self.assertEqual(_reaches(found, "-Wall"), {"early", "late"})
        self.assertEqual(_reaches(found, "-Wextra"), {"late"})

    def test_an_option_reaches_by_its_scope_through_an_alias_and_below_its_directory(self) -> None:
        """An INTERFACE option misses its own target; one set through an alias reaches the target; a subdirectory's
        `add_compile_options` reaches its own targets, not the parent's defined after it."""
        files = {
            "CMakeLists.txt": _lines(
                "project(x C)",
                "add_library(lib l.c)",
                "add_library(ns::lib ALIAS lib)",
                "target_compile_options(lib INTERFACE -Wiface)",
                "target_compile_options(ns::lib PRIVATE -Walias)",
                "add_subdirectory(sub)",
                "add_executable(root r.c)",
            ),
            "sub/CMakeLists.txt": _lines("add_compile_options(-Wsub)", "add_library(sublib s.c)"),
        }
        found = _facts(files)
        reached = {option: _reaches(found, option) for option in ("-Wiface", "-Walias", "-Wsub")}
        self.assertEqual(reached, {"-Wiface": frozenset(), "-Walias": {"lib"}, "-Wsub": {"sublib"}})

    def test_a_subdirectory_has_the_flags_set_before_it_is_added(self) -> None:
        """A subdirectory copies its parent's variables when added (#818): `-Wall` set after misses `sublib`, `-g` set
        before reaches it, and the parent's own targets have its last value whenever defined."""
        files = {
            "CMakeLists.txt": _lines(
                "project(x C)",
                'set(CMAKE_C_FLAGS "-g")',
                "add_subdirectory(sub)",
                "add_executable(early early.c)",
                'set(CMAKE_C_FLAGS "-Wall")',
                "add_subdirectory(late)",
            ),
            "sub/CMakeLists.txt": "add_library(sublib s.c)\n",
            "late/CMakeLists.txt": "add_library(latelib l.c)\n",
        }
        found = _facts(files)
        self.assertEqual(_reaches(found, "-g"), {"sublib"})
        self.assertEqual(_reaches(found, "-Wall"), {"early", "latelib"})

    def test_targets_count_only_where_the_build_defines_them(self) -> None:
        """Not in a lone `cmake -P` script, a function nothing calls, or a command not read (`qt_add_executable`)."""
        found = _facts(
            {
                "CMakeLists.txt": _lines(
                    "add_executable(app a.cpp)",
                    "qt_add_executable(gui b.cpp)",
                    "target_compile_options(gui PRIVATE -Wall)",
                    "function(unused)",
                    "  add_executable(never c.cpp)",
                    "endfunction()",
                    # Called, but only by a function nothing calls.
                    "function(inner)",
                    "  add_library(lib a.c)",
                    "endfunction()",
                    "function(outer)",
                    "  inner()",
                    "endfunction()",
                ),
                "cmake/check.cmake": "add_executable(script d.cpp)\n",
            }
        )
        self.assertEqual([fact.name for fact in found if isinstance(fact, BuildTarget)], ["app"])
        self.assertEqual(_reaches(found, "-Wall"), frozenset())

    def test_without_targets_options_reach_is_not_worked_out(self) -> None:
        self.assertIsNone(_reaches(_listed("add_compile_options(-Wall)"), "-Wall"))


class PresetTests(unittest.TestCase):
    def test_whole_build_settings_in_a_preset_or_not(self) -> None:
        """A variable set for the whole build: in a preset, outside one, or either (#860)."""
        preset = '{"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_C_EXTENSIONS": "ON"}}]}'
        build = "set(CMAKE_C_EXTENSIONS OFF)\n"
        facts = project_facts({"CMakeLists.txt": build, "CMakePresets.json": preset})
        for preset_only, paths in ((True, ["CMakePresets.json"]), (False, ["CMakeLists.txt"]), (None, None)):
            with self.subTest(preset=preset_only):
                found = sorted(
                    each.origin.path for each in whole_build_settings(facts, "CMAKE_C_EXTENSIONS", preset=preset_only)
                )
                self.assertEqual(found, paths or ["CMakeLists.txt", "CMakePresets.json"])

    def test_whole_build_settings_are_cmake_s_own_of_that_name_on_no_target(self) -> None:
        name = "CMAKE_C_EXTENSIONS"
        kept = build_setting(name, "OFF")
        others = (
            build_setting(name, "OFF", build_system="Meson", path="meson.build"),
            build_setting("CMAKE_CXX_EXTENSIONS", "OFF"),
            build_setting(name, "OFF", target="app"),
        )
        self.assertEqual(list(whole_build_settings(Facts([kept, *others]), name, preset=None)), [kept])

    def test_visible_presets_set_their_cache_variables_and_those_they_inherit(self) -> None:
        windows = frozenset({"windows"})
        self.assertEqual(
            _preset_settings(("CMakePresets.json", PRESETS)),
            [
                ("ci", "CMAKE_CXX_FLAGS", "-Wall", None),
                ("ci", "A", "TRUE", None),
                ("ci", "C", "FALSE", None),
                ("win", "CMAKE_CXX_FLAGS", "-Wall", windows),
                ("win", "A", "TRUE", windows),
                ("win", "C", "FALSE", windows),
            ],
        )

    def test_each_directory_s_presets_are_placed_and_a_broken_file_is_unknown_beside_the_rest(self) -> None:
        first = {"configurePresets": ["not a preset", {"name": "dev", "cacheVariables": {"A": "1"}}]}
        second = {"configurePresets": [{"name": "dev", "cacheVariables": {"B": "2"}}]}
        files = {"broken/CMakePresets.json": "{", "a/CMakePresets.json": json.dumps(first)}
        facts = list(preset_facts({**files, "b/CMakePresets.json": json.dumps(second)}))
        reason = "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"
        broken = Origin(path="broken/CMakePresets.json")
        unknown = Unknown(origin=broken, subject="the CMake presets", reason=reason, hides="settings", tools=("CMake",))
        self.assertEqual([fact for fact in facts if isinstance(fact, Unknown)], [unknown])
        placed = [(fact.origin.path, fact.origin.at, fact.value) for fact in facts if isinstance(fact, BuildSetting)]
        at = ("configurePresets", "dev", "cacheVariables")
        self.assertEqual(placed, [("a/CMakePresets.json", (*at, "A"), "1"), ("b/CMakePresets.json", (*at, "B"), "2")])
        named = [(fact.origin.path, fact.origin.at) for fact in facts if isinstance(fact, ConfigurePreset)]
        self.assertEqual(named, [(f"{folder}/CMakePresets.json", ("configurePresets", "dev")) for folder in "ab"])

    def test_a_configure_takes_its_build_type_from_the_presets_where_it_runs(self) -> None:
        """#767: unless it gives one with `-D`; other cmake commands configure nothing."""
        presets = {"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_BUILD_TYPE": "Release"}}]}
        files = {"sub/CMakePresets.json": json.dumps(presets)}
        for line, expected in (
            ("cmake --preset ci", {"release"}),
            ("cmake --preset ci -DCMAKE_BUILD_TYPE=Debug", set()),
            ("cmake --build --preset ci", set()),
        ):
            with self.subTest(line=line):
                found = replace(ci_command(line), directory="sub")
                self.assertEqual(preset_build_types(found, files.get), expected)

    def test_a_preset_s_flags_reach_every_target_there_is(self) -> None:
        presets = {"configurePresets": [{"name": "dev", "cacheVariables": {"CMAKE_CXX_FLAGS": "-Wall"}}]}
        base = "cmake_minimum_required(VERSION 3.21)\nproject(a CXX)\n"
        for build, reaches in ((base + "add_executable(app main.cpp)\n", frozenset({"app"})), (base, None)):
            with self.subTest(reaches=reaches):
                facts = project_facts(
                    {"CMakeLists.txt": build, "main.cpp": "", "CMakePresets.json": json.dumps(presets)}
                )
                found = [fact for fact in facts.of(CompilerOption) if fact.origin.path == "CMakePresets.json"]
                self.assertEqual([(fact.option, fact.reaches) for fact in found], [("-Wall", reaches)])

    def test_user_presets_inherit_the_projects(self) -> None:
        user = {"configurePresets": [{"name": "mine", "inherits": "ci", "cacheVariables": {"D": "1"}}]}
        found = _preset_settings(("CMakePresets.json", PRESETS), ("CMakeUserPresets.json", user))
        self.assertEqual([setting for setting in found if setting[0] == "mine"][-1], ("mine", "D", "1", None))
        facts = preset_facts({"CMakePresets.json": json.dumps(PRESETS)})
        self.assertIn("-Wall", [fact.option for fact in facts if isinstance(fact, CompilerOption)])

    def test_host_conditions(self) -> None:
        not_windows = frozenset(PLATFORMS) - {"windows"}
        linux_or_mac = frozenset({"linux", "macos"})
        for condition, expected in (
            ({"type": "notEquals", "lhs": HOST, "rhs": "Windows"}, [_preset(platforms=not_windows)]),
            ({"type": "inList", "string": HOST, "list": ["Linux", "Darwin"]}, [_preset(platforms=linux_or_mac)]),
            ({"type": "notInList", "string": HOST, "list": "Linux"}, [_preset()]),
            (
                {"type": "not", "condition": {"type": "equals", "lhs": HOST, "rhs": "Windows"}},
                [_preset(platforms=not_windows)],
            ),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(_preset_condition(condition), expected)

    def test_other_conditions(self) -> None:
        unknown = [_preset("the preset's condition")]
        for condition, expected in (
            ({"type": "anyOf", "conditions": [{"type": "const", "value": True}]}, [_preset()]),
            ({"type": "allOf", "conditions": [{"type": "const", "value": False}]}, []),
            (
                {"type": "anyOf", "conditions": [{"type": "const", "value": False}, {"type": "const", "value": True}]},
                [_preset()],
            ),
            (
                {"type": "allOf", "conditions": [{"type": "const", "value": False}, {"type": "const", "value": True}]},
                [],
            ),
            ({"type": "matches", "string": "x", "regex": "x"}, unknown),
            (False, []),
            ("odd", unknown),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(_preset_condition(condition), expected)

    def test_presets_that_do_not_parse_are_unknown(self) -> None:
        [unknown] = preset_facts({"CMakePresets.json": "{"})
        if not isinstance(unknown, Unknown):
            self.fail(f"not an Unknown: {unknown}")
        self.assertEqual(
            replace(unknown, reason=""),
            Unknown(
                origin=Origin(path="CMakePresets.json"),
                subject="the CMake presets",
                reason="",
                hides="settings",
                tools=("CMake",),
            ),
        )
        self.assertEqual(list(preset_facts({"CMakePresets.json": "[]"})), [])


CUSTOM_TARGETS = {
    "CMakeLists.txt": _lines(
        "project(app)",
        "find_program(TIDY clang-tidy)",
        "add_custom_target(lint COMMAND ${TIDY} -p build src/a.cpp COMMAND echo done DEPENDS format VERBATIM)",
        "add_custom_target(format clang-format -i src/a.cpp)",
        "add_custom_target(always ALL COMMAND echo built)",
        "add_custom_target(docs)",
        "add_dependencies(docs lint)",
        "add_custom_target()",
        "add_dependencies()",
        "add_custom_command(OUTPUT gen.h gen.c COMMAND generate gen MAIN_DEPENDENCY gen.in DEPENDS tool COMMENT x)",
        "add_custom_command(TARGET format POST_BUILD COMMAND echo after)",
        "add_custom_target(generated DEPENDS gen.c)",
        "add_custom_target(tool COMMAND echo tool)",
    ),
    "tools/CMakeLists.txt": _lines("add_custom_target(check COMMAND ./run.sh WORKING_DIRECTORY x)"),
}


def _expanded(line: str) -> list[tuple[tuple[str, ...], str | None, str]]:
    with temp_project({**CUSTOM_TARGETS, **github_job("lint", line)}) as root:
        facts = make_context(root).facts
    return [(fact.argv, fact.directory, str(fact.origin)) for fact in facts.of(Command) if fact.via]


class CustomTargetTests(unittest.TestCase):
    def test_building_a_custom_target_runs_its_commands_after_its_dependencies(self) -> None:
        self.assertEqual(
            _expanded("cmake --build build --target docs lint check -j 4"),
            [
                (("clang-format", "-i", "src/a.cpp"), None, "CMakeLists.txt:4:1 (add_custom_target)"),
                (("clang-tidy", "-p", "build", "src/a.cpp"), None, "CMakeLists.txt:3:1 (add_custom_target)"),
                (("echo", "done"), None, "CMakeLists.txt:3:1 (add_custom_target)"),
                (("./run.sh",), "tools", "tools/CMakeLists.txt:1:1 (add_custom_target)"),
            ],
        )

    def test_a_custom_target_s_dependencies_end_at_the_next_keyword(self) -> None:
        """`DEPENDS app COMMAND pytest tests`: app is the dependency; `pytest` and `tests` are no targets (#847)."""
        lists = _lines(
            "project(app)",
            "add_custom_target(check DEPENDS app COMMAND pytest tests)",
            "add_custom_target(app COMMAND echo app)",
            "add_custom_target(pytest COMMAND echo not-a-dependency)",
        )
        files = {"CMakeLists.txt": lists, **github_job("build", "cmake --build build --target check")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual([fact.argv for fact in facts.of(Command) if fact.via], [("echo", "app"), ("pytest", "tests")])

    def test_an_all_target_s_command_may_follow_all_and_only_its_own_keywords_end_depends(self) -> None:
        """`OUTPUT` is `add_custom_command`'s keyword, not `add_custom_target`'s: here it names a target (#847)."""
        lists = _lines(
            "project(app)",
            "add_custom_target(check ALL echo checked DEPENDS gen OUTPUT)",
            "add_custom_target(gen COMMAND echo gen)",
            "add_custom_target(OUTPUT COMMAND echo output)",
        )
        files = {"CMakeLists.txt": lists, **github_job("build", "cmake --build build --target check")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        run = [fact.argv for fact in facts.of(Command) if fact.via]
        self.assertEqual(run, [("echo", "gen"), ("echo", "output"), ("echo", "checked")])

    def test_a_target_built_already_is_skipped_and_the_rest_still_run(self) -> None:
        """`--target a all`: `a` is built once, and `b`, the other `ALL` target, still runs."""
        lists = "project(app)\nadd_custom_target(a ALL COMMAND echo a)\nadd_custom_target(b ALL COMMAND echo b)\n"
        files = {"CMakeLists.txt": lists, **github_job("build", "cmake --build build --target a all")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual([fact.argv for fact in facts.of(Command) if fact.via], [("echo", "a"), ("echo", "b")])

    def test_a_target_depending_on_a_custom_commands_output_runs_its_commands(self) -> None:
        self.assertEqual(
            _expanded("cmake --build build --target generated"),
            [
                (("echo", "tool"), None, "CMakeLists.txt:13:1 (add_custom_target)"),
                (("generate", "gen"), None, "CMakeLists.txt:10:1 (add_custom_command)"),
            ],
        )

    def test_a_cmake_script_runs_the_commands_it_executes_with_the_variables_defined(self) -> None:
        script = 'execute_process(COMMAND run ${KIND} RESULT_VARIABLE r COMMAND echo "${MODE}")\n'
        files = {"CMakeLists.txt": "project(app)\n", "tools/run.cmake": script}
        lines = {
            "cmake -DKIND=unit -D MODE:STRING=fast -P tools/run.cmake": [("run", "unit"), ("echo", "fast")],
            "cmake -P tools/missing.cmake": [],
            "cmake -P": [],
            "cmake -DKIND=unit": [],
        }
        for line, expected in lines.items():
            with self.subTest(line=line), temp_project({**files, **github_job("test", line)}) as root:
                facts = make_context(root).facts
                self.assertEqual([fact.argv for fact in facts.of(Command) if fact.via], expected)

    def test_a_cmake_script_has_its_own_directory_and_list_file(self) -> None:
        script = (
            "execute_process(COMMAND echo ${CMAKE_CURRENT_LIST_DIR} ${CMAKE_CURRENT_LIST_FILE} ${CMAKE_SOURCE_DIR})\n"
        )
        files = {"CMakeLists.txt": "project(app)\n", "run.cmake": script, **github_job("test", "cmake -P run.cmake")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        run = [(fact.argv, str(fact.origin)) for fact in facts.of(Command) if fact.via]
        self.assertEqual(run, [(("echo", ".", "run.cmake", "."), "run.cmake:1:1 (execute_process)")])

    def test_a_cmake_script_that_cannot_be_evaluated_is_unknown(self) -> None:
        scripts = {
            "if(A)\n": "line 1: if() is never closed with endif()",
            "set(A 1)\n" * 5: "evaluation stopped after 3",
        }
        for script, reason in scripts.items():
            files = {"run.cmake": script, **github_job("test", "cmake -P run.cmake")}
            with (
                self.subTest(reason=reason),
                temp_project(files) as root,
                mock.patch.object(evaluation, "MOST_COMMANDS", 3),
            ):
                unknowns = [
                    fact for fact in make_context(root).facts.of(Unknown) if fact.subject.startswith("the CMake script")
                ]
            self.assertTrue(unknowns and unknowns[0].reason.startswith(reason), unknowns)

    def test_a_cmake_script_nested_too_deeply_to_evaluate_is_unknown(self) -> None:
        """Read in part, it hides commands: unknown, not a crash (#852)."""
        files = {"run.cmake": "message(x)\n", **github_job("test", "cmake -P run.cmake")}
        with temp_project(files) as root, mock.patch.object(evaluation, "step", side_effect=RecursionError):
            unknowns = [(fact.subject, fact.reason) for fact in make_context(root).facts.of(Unknown)]
        self.assertEqual(unknowns, [("the CMake script run.cmake", "nested too deeply to read")])

    def test_a_cmake_script_run_in_its_folder_includes_its_neighbours(self) -> None:
        files = {
            "CMakeLists.txt": "project(app)\n",
            "tools/run.cmake": "include(common.cmake)\nexecute_process(COMMAND run ${KIND})\n",
            "tools/common.cmake": "set(KIND unit)\n",
            **github_job("test", "cd tools && cmake -P run.cmake"),
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual([fact.argv for fact in facts.of(Command) if fact.via], [("run", "unit")])

    def test_a_cmake_script_s_problem_is_placed_where_it_is(self) -> None:
        files = {"tools/bad.cmake": "set(A 1)\nif(A)\n", **github_job("test", "cmake -P tools/bad.cmake")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        (unknown,) = (fact for fact in facts.of(Unknown) if fact.subject == "the CMake script tools/bad.cmake")
        self.assertEqual((unknown.origin.path, unknown.origin.span), ("tools/bad.cmake", Span(2)))

    def test_a_build_without_targets_builds_every_all_target(self) -> None:
        expected = [(("echo", "built"), None, "CMakeLists.txt:5:1 (add_custom_target)")]
        self.assertEqual(_expanded("cmake --build build"), expected)

    def test_other_commands_are_not_expanded(self) -> None:
        # (`make lint` in a directory CMake configures in place builds the CMake target: see the Make expander.)
        for line in ("cmake -S . -B build", "cmake --build build --target missing"):
            with self.subTest(line=line):
                self.assertEqual(_expanded(line), [])

    def test_a_project_is_evaluated_once(self) -> None:
        with temp_project({"CMakeLists.txt": "add_compile_options(-Wall)\n"}) as root:
            context = make_context(root)
            self.assertIs(cmake.cmake_project(context), cmake.cmake_project(context))
            [option] = context.facts.of(CompilerOption)
        self.assertEqual(option.origin, _At("CMakeLists.txt", "add_compile_options", 1))


class GuardTests(unittest.TestCase):
    def test_what_each_if_tests_is_recorded_as_written(self) -> None:
        found = _listed(
            "if(CMAKE_SOURCE_DIR STREQUAL CMAKE_BINARY_DIR)",
            '  message(FATAL_ERROR "no")',
            "elseif(NOT PROJECT_IS_TOP_LEVEL)",
            "else()",
            "endif()",
            'cmake_dependent_option(p_TESTS "" ON "PROJECT_IS_TOP_LEVEL;BUILD_TESTING" OFF)',
            # Without its forced value, still its condition; an `option` has none.
            'cmake_dependent_option(p_DOCS "" ON "BUILD_DOCS")',
            'option(p_X "" ON EXTRA)',
        )
        guards = [fact.value for fact in found if isinstance(fact, Setting) and fact.key == "guard"]
        self.assertEqual(
            guards,
            [
                "CMAKE_SOURCE_DIR STREQUAL CMAKE_BINARY_DIR",
                "NOT PROJECT_IS_TOP_LEVEL",
                "PROJECT_IS_TOP_LEVEL;BUILD_TESTING",
                "BUILD_DOCS",
            ],
        )
        self.assertTrue(
            all(fact.tool == "CMake" for fact in found if isinstance(fact, Setting) and fact.key == "guard")
        )


def _guards(*lines: str) -> list[object]:
    return [fact.value for fact in _listed(*lines) if isinstance(fact, Setting) and fact.key == "guard"]


class ResolvedPathTests(unittest.TestCase):
    def test_a_guard_reads_a_resolved_path_as_the_path(self) -> None:
        for resolving in (
            'file(REAL_PATH "${CMAKE_SOURCE_DIR}" dir)',
            'get_filename_component(dir "${CMAKE_SOURCE_DIR}" ABSOLUTE)',
        ):
            with self.subTest(resolving):
                self.assertEqual(_guards(resolving, "if(${dir})", "endif()"), ["${CMAKE_SOURCE_DIR}"])

    def test_other_file_and_path_operations_resolve_nothing(self) -> None:
        for other in (
            'file(TO_CMAKE_PATH "${CMAKE_SOURCE_DIR}" dir)',
            'file(REAL_PATH "${CMAKE_SOURCE_DIR}")',
            'get_filename_component(dir "${CMAKE_SOURCE_DIR}" NAME)',
            "get_filename_component(dir x)",
            'cmake_path(ABSOLUTE_PATH "${CMAKE_SOURCE_DIR}" dir)',
        ):
            with self.subTest(other):
                self.assertEqual(_guards(other, "if(${dir})", "endif()"), ["${dir}"])


class StringAndSeparateArgumentsTests(unittest.TestCase):
    def test_string_append_needs_a_variable(self) -> None:
        found = _listed(
            "string(APPEND)", 'string(APPEND FLAGS "-Wall")', "string(PREPEND)", "add_compile_options(${FLAGS})"
        )
        self.assertEqual([option for option, _, _ in _options(found)], ["-Wall"])

    def test_string_append_with_nothing_to_add_leaves_the_variable_alone(self) -> None:
        found = _listed('set(FLAGS "-Wall")', "string(APPEND FLAGS)", "add_compile_options(${FLAGS})")
        self.assertEqual([option for option, _, _ in _options(found)], ["-Wall"])

    def test_each_separated_word_comes_from_where_its_value_was_set(self) -> None:
        found = _listed('set(MORE "-Wshadow -Wconversion")', "separate_arguments(MORE)", "add_compile_options(${MORE})")
        origins = [fact.origin for fact in found if isinstance(fact, CompilerOption)]
        self.assertEqual(origins, [_At("CMakeLists.txt", "set", 1)] * 2)


class EvaluationEdgeTests(unittest.TestCase):
    def test_an_argument_a_function_passes_on_comes_from_where_its_value_was_set(self) -> None:
        """A function's parameter keeps the origin of the value the call passed (upstream #304)."""
        found = _listed("set(W -Wall)", "function(f x)", "  add_compile_options(${x})", "endfunction()", "f(${W})")
        origins = [fact.origin for fact in found if isinstance(fact, CompilerOption)]
        self.assertEqual(origins, [_At("CMakeLists.txt", "set", 1)])

    def test_a_test_generator_expression_as_a_value_is_one_or_zero_per_build(self) -> None:
        """`$<CONFIG:Debug>` written as a value is 1 in Debug builds and 0 in the others (upstream #304)."""
        found = _listed("add_compile_options(-DDEBUG=$<CONFIG:Debug>)")
        by_value = {option: applies.configurations for option, _, applies in _options(found)}
        self.assertEqual(by_value["-DDEBUG=1"], frozenset({"debug"}))
        self.assertNotIn("debug", by_value["-DDEBUG=0"] or {"debug"})

    def test_project_names_the_project(self) -> None:
        """`${PROJECT_NAME}` is the name project() gave (upstream #305)."""
        found = _listed(
            "project(app)",
            "add_executable(${PROJECT_NAME} a.cpp)",
            "target_compile_options(${PROJECT_NAME} PRIVATE -Wall)",
        )
        self.assertEqual([target for _, target, _ in _options(found)], ["app"])

    def test_a_quoted_first_argument_with_values_per_build_is_one_argument(self) -> None:
        found = _listed(
            "if(MSVC)",
            "  set(X /W4)",
            "else()",
            "  set(X -Wall)",
            "endif()",
            "function(f)",
            "  add_compile_options(${ARGV1})",
            "endfunction()",
            'f("${X}" -Wextra)',
        )
        self.assertEqual([option for option, _, _ in _options(found)], ["-Wextra"])

    def test_a_single_value_keyword_takes_one_word(self) -> None:
        found = _listed(
            "function(f)",
            '  cmake_parse_arguments(ARG "" "FLAG" "MORE" ${ARGN})',
            "  add_compile_options(${ARG_FLAG})",
            "  add_link_options(${ARG_UNPARSED_ARGUMENTS})",
            "endfunction()",
            "f(FLAG -Wall -pie)",
        )
        self.assertEqual([option for option, _, _ in _options(found)], ["-Wall", "-pie"])
        linking = [fact.option for fact in found if isinstance(fact, CompilerOption) and fact.linking]
        self.assertEqual(linking, ["-pie"])

    def test_a_file_with_an_include_guard_is_evaluated_once_and_others_each_time(self) -> None:
        including = ("include(guarded.cmake)", "include(guarded.cmake)", "include(plain.cmake)", "include(plain.cmake)")
        files = {
            "CMakeLists.txt": _lines(*including),
            "guarded.cmake": _lines(
                "include_guard()", "if(G)", "  add_compile_options(-DG_TWICE)", "endif()", "set(G ON)"
            ),
            "plain.cmake": _lines("if(P)", "  add_compile_options(-DP_TWICE)", "endif()", "set(P ON)"),
        }
        # Conditions are evaluated symbolically, so each evaluation adds the option, under its condition.
        self.assertEqual([option for option, _, _ in _options(_facts(files))], ["-DG_TWICE", "-DP_TWICE", "-DP_TWICE"])

    def test_a_listed_word_comes_from_the_list_command(self) -> None:
        found = _listed("list(APPEND FLAGS -Wall)", "add_compile_options(${FLAGS})")
        origins = [fact.origin for fact in found if isinstance(fact, CompilerOption)]
        self.assertEqual(origins, [_At("CMakeLists.txt", "list", 1)])


class LoopAndCallOriginTests(unittest.TestCase):
    def _options_with_origins(self, *lines: str, **files: str) -> list[tuple[str, Origin]]:
        found = _facts({"CMakeLists.txt": _lines(*lines), **files})
        return [(fact.option, fact.origin) for fact in found if isinstance(fact, CompilerOption)]

    def test_foreach_in_items_and_in_lists(self) -> None:
        found = self._options_with_origins(
            'set(FLAGS "-Wall;-Wextra")',
            "foreach(flag IN ITEMS -Wshadow -Wconversion)",
            "  add_compile_options(${flag})",
            "endforeach()",
            "foreach(flag IN LISTS FLAGS)",
            "  add_compile_options(${flag})",
            "endforeach()",
        )
        at_set = _At("CMakeLists.txt", "set", 1)
        self.assertEqual([option for option, _ in found], ["-Wshadow", "-Wconversion", "-Wall", "-Wextra"])
        # A listed element comes from where the list was set.
        self.assertEqual([origin for option, origin in found if option in ("-Wall", "-Wextra")], [at_set, at_set])

    def test_zip_lists_are_not_followed(self) -> None:
        found = self._options_with_origins(
            "set(A x y)", "foreach(pair IN ZIP_LISTS A)", "  add_compile_options(-D${pair})", "endforeach()"
        )
        self.assertEqual([option for option, _ in found], ["-D${pair}"])

    def test_a_function_s_options_come_from_the_file_that_defines_it(self) -> None:
        helpers = _lines("function(warn)", "  add_compile_options(-Wall)", "endfunction()")
        found = self._options_with_origins("include(cmake/helpers.cmake)", "warn()", **{"cmake/helpers.cmake": helpers})
        self.assertEqual(found, [("-Wall", _At("cmake/helpers.cmake", "add_compile_options", 2))])

    def test_add_definitions_keeps_where_each_definition_was_set(self) -> None:
        found = self._options_with_origins('set(DEFS "-DA -DB")', "add_definitions(${DEFS} -DC)")
        at_set = _At("CMakeLists.txt", "set", 1)
        self.assertEqual(
            found, [("-DA", at_set), ("-DB", at_set), ("-DC", _At("CMakeLists.txt", "add_definitions", 2))]
        )

    def test_set_property_on_a_target_skips_the_append_keywords_and_on_global_has_no_target(self) -> None:
        found = _listed(
            "add_library(t a.c)",
            "set_property(TARGET t APPEND_STRING PROPERTY COMPILE_OPTIONS -Wall)",
            "set_property(GLOBAL PROPERTY COMPILE_OPTIONS -Wextra)",
            "set_property(SOURCE a.c PROPERTY COMPILE_OPTIONS -Wshadow)",
        )
        self.assertEqual(
            [(option, target) for option, target, _ in _options(found)], [("-Wall", "t"), ("-Wextra", None)]
        )


# curl's CMakeLists.txt (upstream #469): CURL_LIBS gains one imported target per optional dependency, each under its
# own option; the loop that writes libcurl.pc then sets `_explicit_libs` again for each target that exists.
_CURL_DEPENDENCIES = ("openssl", "gnutls", "wolfssl", "mbedtls", "zlib", "brotli", "zstd", "nghttp2", "nghttp3")
CURL_LIBS = (
    *(f"if(CURL_USE_{name.upper()})\n  list(APPEND CURL_LIBS CURL::{name})\nendif()" for name in _CURL_DEPENDENCIES),
    "foreach(_lib IN LISTS CURL_LIBS)",
    '  if(TARGET "${_lib}")',
    '    set(_explicit_libs "")',
    "    list(APPEND _explicit_libs ${_lib})",
    "  endif()",
    "endforeach()",
    "add_compile_options(-Wall ${_explicit_libs})",
)


class ConditionGrowthTests(unittest.TestCase):
    def test_a_value_set_again_on_each_pass_of_a_loop_stays_one_item(self) -> None:
        """Each build holds the value of one pass, so the empty value each pass sets is one item, not one per pass."""
        scope = evaluation.Scope()
        names = [f"PASS_{index}" for index in range(6)]
        for name in names:
            scope.assign("found", (Item(""),), requiring(name))
        self.assertEqual(scope.get("found"), (Item("", either(*map(requiring, names))),))
        scope.assign("found", (Item("a"), Item("")), requiring("LAST"))
        self.assertEqual([item.text for item in scope.get("found") or ()], ["a", ""])

    def test_curls_loop_over_its_optional_libraries_is_followed(self) -> None:
        found = _listed(*CURL_LIBS)
        self.assertEqual([option for option, _, _ in _options(found)][:1], ["-Wall"])
        self.assertEqual([fact for fact in found if isinstance(fact, (Unknown, PartlyRead))], [])

    def test_builds_too_complex_to_follow_are_not_known_and_noted(self) -> None:
        """Conditions are kept for the whole process, so ones another test built (the loop above, unbounded) add no
        nodes: the bounded reading gets requirement names of its own, and holds whichever test runs first."""
        _listed(*CURL_LIBS)
        fresh = [line.replace("CURL_USE_", f"CURL_USE_{uuid.uuid4().hex}_") for line in CURL_LIBS]
        with mock.patch.object(conditions, "MOST_NODES", 40):
            found = _listed(*fresh)
        self.assertEqual(
            sorted({option for option, _, _ in _options(found)}),
            sorted({"-Wall", "${_explicit_libs}", *(f"CURL::{name}" for name in _CURL_DEPENDENCIES)}),
        )
        notes = [(fact.subject, fact.reason) for fact in found if isinstance(fact, PartlyRead)]
        self.assertEqual(notes, [("the CMake file CMakeLists.txt", evaluation.TOO_COMPLEX)])
        self.assertEqual([fact for fact in found if isinstance(fact, Unknown)], [])
        requires = {requirement for _, _, applies in _options(found) for requirement in applies.requires or ()}
        self.assertTrue(any(requirement.endswith("(too complex to follow)") for requirement in requires), requires)


# pybind11 (upstream #482): its C++ tests are executables of tests/ that custom targets run, and CI builds the targets.
PYBIND11 = {
    "CMakeLists.txt": _lines("project(pybind11 CXX)", "add_subdirectory(tests)"),
    "include/pybind11/pybind11.h": "",
    "tests/CMakeLists.txt": _lines(
        "add_custom_target(check)",
        "add_subdirectory(test_with_catch)",
        "add_subdirectory(pure_cpp)",
    ),
    "tests/test_with_catch/CMakeLists.txt": _lines(
        "add_executable(test_with_catch catch.cpp test_interpreter.cpp)",
        "add_custom_target(",
        "  cpptest",
        '  COMMAND "$<TARGET_FILE:test_with_catch>"',
        "  DEPENDS test_with_catch",
        '  WORKING_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}"',
        "  USES_TERMINAL)",
    ),
    "tests/test_with_catch/catch.cpp": "",
    "tests/test_with_catch/test_interpreter.cpp": "",
    "tests/pure_cpp/CMakeLists.txt": _lines(
        "add_executable(smart_holder_poc_test smart_holder_poc_test.cpp)",
        "add_custom_target(test_pure_cpp COMMAND smart_holder_poc_test)",
        "add_dependencies(check test_pure_cpp)",
    ),
    "tests/pure_cpp/smart_holder_poc_test.cpp": "",
}
# luanti (upstream #482): the engine is built with its unit tests in, and runs them when asked (`--run-unittests`).
LUANTI = {
    "CMakeLists.txt": _lines("project(luanti CXX)", "set(BUILD_UNITTESTS TRUE)", "add_subdirectory(src)"),
    "src/CMakeLists.txt": _lines(
        "project(luanti)",
        "if(BUILD_UNITTESTS)",
        "  add_subdirectory(unittest)",
        "endif()",
        "set(common_SRCS server.cpp ${unittest_SRCS})",
        "list(APPEND client_SRCS ${common_SRCS} main.cpp)",
        "add_executable(${PROJECT_NAME})",
        "target_sources(${PROJECT_NAME} PRIVATE ${client_SRCS})",
    ),
    "src/unittest/CMakeLists.txt": _lines(
        "set(unittest_SRCS",
        "  ${CMAKE_CURRENT_SOURCE_DIR}/test.cpp",
        "  ${CMAKE_CURRENT_SOURCE_DIR}/test_ban.cpp",
        "  PARENT_SCOPE)",
    ),
    "src/main.cpp": "",
    "src/server.cpp": "",
    "src/unittest/test.cpp": "",
    "src/unittest/test_ban.cpp": "",
}


class TestExecutableTests(unittest.TestCase):
    def _result(self, files: dict[str, str], *lines: str) -> Result:
        with temp_project({**files, **github_job("ubuntu-latest", *lines)}) as root:
            return run_check(tests_run, make_context(root))

    def test_a_custom_target_that_runs_a_test_executable_runs_tests(self) -> None:
        """pybind11's `cmake --build build --target cpptest`, and `check`, which depends on `test_pure_cpp`."""
        for target in ("cpptest", "check"):
            with self.subTest(target=target):
                result = self._result(PYBIND11, "cmake -S . -B build", f"cmake --build build --target {target}")
                self.assertEqual(result.status, Status.PASS, result.message)
                self.assertIn("run by a test executable", result.message)

    def test_test_executables_not_run_by_ci(self) -> None:
        result = self._result(PYBIND11, "cmake -S . -B build", "cmake --build build")
        self.assertEqual(result.status, Status.FAIL, result.message)
        self.assertIn(
            "test executables (add_executable of test sources) that a custom target or CI runs: 2 files",
            result.message,
        )

    def test_a_custom_target_that_runs_the_product_runs_no_tests(self) -> None:
        files = {
            "CMakeLists.txt": _lines(
                "project(app CXX)", "add_executable(app main.cpp)", "add_custom_target(run COMMAND app)"
            ),
            "main.cpp": "",
        }
        result = self._result(files, "cmake --build build --target run")
        self.assertEqual(result.status, Status.FAIL, result.message)

    def test_ci_runs_the_engines_unit_tests(self) -> None:
        """luanti: `./bin/luanti --run-unittests`, on Windows `bin\\Release\\luanti.exe --run-unittests`."""
        for line in ("./bin/luanti --run-unittests", "bin\\\\Release\\\\luanti.exe --run-unittests"):
            with self.subTest(line=line):
                result = self._result(LUANTI, "./util/ci/build.sh", line)
                self.assertEqual(result.status, Status.PASS, result.message)

    def test_running_an_executable_with_tests_in_for_something_else_runs_no_tests(self) -> None:
        for line in ("./bin/luanti --version", "luanti --run-unittests"):
            with self.subTest(line=line):
                result = self._result(LUANTI, line)
                self.assertEqual(result.status, Status.FAIL, result.message)

    def test_which_executables_are_built_from_test_sources(self) -> None:
        found = _listed(
            "add_executable(parser_tests parser_test.cc ParserTests.cpp)",
            "add_executable(app WIN32 main.cpp $<TARGET_OBJECTS:common>)",
            "target_sources(app PRIVATE tests/app_main.cpp)",
            "target_sources(missing PRIVATE test.cpp)",
            "add_executable(tool IMPORTED)",
            "add_executable(test_alias ALIAS parser_tests)",
            "add_executable()",
        )
        settings = [fact.value for fact in found if isinstance(fact, Setting) and fact.key == "test executable"]
        self.assertEqual(settings, [("parser_tests", True), ("app", False)])

    def test_an_executable_ctests_tests_run_is_ctests(self) -> None:
        """cJSON's `add_test(NAME t COMMAND "${CMAKE_CURRENT_BINARY_DIR}/t")`, and a discovered target."""
        found = _listed(
            "enable_testing()",
            "add_executable(parse_tests tests/parse.c)",
            'add_test(NAME parse COMMAND "${CMAKE_CURRENT_BINARY_DIR}/parse_tests")',
            "add_executable(unit tests/unit.cpp)",
            "catch_discover_tests(unit)",
            "add_executable(other tests/other.cpp)",
        )
        settings = [fact.value for fact in found if isinstance(fact, Setting) and fact.key == "test executable"]
        self.assertEqual(settings, [("other", True)])


class FindProgramTests(unittest.TestCase):
    """`find_program`: the variable holds the first name searched for, set where the call is."""

    def test_the_first_name_searched_for(self) -> None:
        found = [first_searched(words) for words in (["V", "a", "b"], ["V", "NAMES", "a", "b"], ["V"], ["V", "NAMES"])]
        self.assertEqual(found, ["a", "a", None, None])

    def test_the_variable_is_set_in_its_name_s_builds_and_what_uses_it_points_at_the_call(self) -> None:
        build = """cmake_minimum_required(VERSION 3.21)
project(a CXX)
if(WIN32)
  set(V TIDY)
endif()
find_program(${V} clang-tidy)
find_program(T NAMES clang-tidy-18)
set(CMAKE_CXX_CLANG_TIDY ${T})
"""
        facts = project_facts({"CMakeLists.txt": build})
        found = {fact.name: fact for fact in facts.of(BuildSetting)}
        self.assertEqual(found["TIDY"].applies, Applies(platforms=frozenset({"windows"})))
        tidy = found["CMAKE_CXX_CLANG_TIDY"]
        self.assertEqual((tidy.value, str(tidy.origin)), ("clang-tidy-18", "CMakeLists.txt:7:1 (find_program)"))
