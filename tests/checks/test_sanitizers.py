"""The sanitizers check: C and C++ build with ASan and UBSan in some configuration, and TSan where threads are used
(one warns, none fails); Rust
runs Miri or builds with -Zsanitizer; Go runs the race detector."""

from __future__ import annotations

import json
import re
import unittest
from typing import ClassVar

from project_validator.c_family.sanitizers import ASAN, TSAN_HINT, _configured, _settings, threaded
from project_validator.checks.sanitizers import sanitizers
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.go import GO, cgo
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts, Origin, Setting
from project_validator.facts.build import BuildUse
from project_validator.facts.practices import Evidence
from project_validator.facts.structure import Unit
from project_validator.facts.tools import reports_only
from project_validator.runner import run_check
from tests.support import (
    BARE_PROJECT,
    WELL_CONFIGURED,
    WELL_CONFIGURED_GO,
    WELL_CONFIGURED_RUST,
    build_setting,
    c_family_layouts_built_with,
    github_job,
    layout_project,
    make_context,
    project_facts,
    run_as,
    run_in_layout,
    temp_project,
)

BOTH = Result.passed("sanitizers are enabled: AddressSanitizer, UndefinedBehaviorSanitizer")
HINT = (
    "build with -fsanitize=address,undefined (MSVC: /fsanitize=address) in at least one configuration, behind an "
    "option CI turns on (Meson: -Db_sanitize=address,undefined)"
)
NONE = Result.failed("no sanitizers found; enable AddressSanitizer, UndefinedBehaviorSanitizer", HINT)
PROJECT = "project(p LANGUAGES CXX)\n"


def _cmake(
    test: unittest.TestCase, build: str, ci: dict[str, str] | None = None, options: Options | None = None
) -> Result:
    return run_in_layout(test, "CMake C++", sanitizers, {"CMakeLists.txt": PROJECT + build, **(ci or {})}, options)


class SanitizersTests(unittest.TestCase):
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertEqual(sanitizers.languages, C_FAMILY | {"Rust", "Go", "Swift"})


class SanitizerSettingsTests(unittest.TestCase):
    """`_configured` and `_settings` run when their module loads, before any test: called here, for ASan."""

    def test_the_command_line_settings_that_turn_it_on(self) -> None:
        configured = re.compile("|".join(_configured(ASAN)))
        words = {
            "-DENABLE_SANITIZER_ADDRESS=ON": True,
            "-Dmyproject_ENABLE_SANITIZER_ADDRESS:BOOL=TRUE": True,
            "-Db_sanitize=undefined,address": True,
            "-DENABLE_SANITIZER_ADDRESS=OFF": False,
            "-DENABLE_SANITIZER_THREAD=ON": False,
            "-Db_sanitize=undefined": False,
        }
        self.assertEqual({word: bool(configured.search(word)) for word in words}, words)

    def test_the_build_settings_that_turn_it_on(self) -> None:
        option = frozenset({"SANITIZE"})
        facts = Facts(
            [
                build_setting("ENABLE_SANITIZER_ADDRESS", "ON", requires=option),
                build_setting("myproject_ENABLE_SANITIZER_ADDRESS", "OFF", path="off/CMakeLists.txt"),
                build_setting("ENABLE_SANITIZER_THREAD", "ON", path="thread/CMakeLists.txt"),
                build_setting("ENABLE_SANITIZER_ADDRESS", "ON", build_system="Meson", path="m/meson.build"),
                build_setting("b_sanitize", "undefined,address", build_system="Meson", path="meson.build"),
                build_setting("b_sanitize", "undefined", build_system="Meson", path="ub/meson.build"),
                build_setting("b_sanitize", "address", path="cmake/CMakeLists.txt"),
                build_setting("other", "address", build_system="Meson", path="other/meson.build"),
            ]
        )
        [found] = _settings(ASAN)
        self.assertEqual(list(found(facts, None)), [Evidence("CMakeLists.txt", option), Evidence("meson.build")])


class CAndCxxSanitizersTests(unittest.TestCase):
    def test_the_well_configured_project_passes_and_the_bare_one_fails(self) -> None:
        for layout in c_family_layouts_built_with(sanitizers, "CMake"):
            with layout_project(self, layout, WELL_CONFIGURED) as root:
                self.assertEqual(sanitizers.run(make_context(root)).status, Status.PASS)
        self.assertEqual(run_in_layout(self, "CMake C++", sanitizers, BARE_PROJECT), NONE)

    def test_both_sanitizers_pass_in_one_option_or_two(self) -> None:
        for build in (
            "add_compile_options(-fsanitize=address,undefined)\n",
            "add_compile_options(-fsanitize=undefined -fsanitize=address)\n",
            "target_compile_options(app PRIVATE -fsanitize=address,undefined,leak)\n",
            'set(CMAKE_CXX_FLAGS "${CMAKE_CXX_FLAGS} -fsanitize=address,undefined")\n',
            "target_link_libraries(app PRIVATE -fsanitize=address,undefined)\n",
        ):
            with self.subTest(build=build):
                self.assertEqual(_cmake(self, build), BOTH)

    def test_behind_an_option_counts_only_where_ci_turns_it_on(self) -> None:
        """EnergyPlus: sanitizer options no CI configure turns on are no sanitizer run (docs/rules.md section 2)."""
        build = (
            'option(ENABLE_SANITIZERS "" OFF)\nif(ENABLE_SANITIZERS)\n'
            "  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
        )
        self.assertEqual(_cmake(self, build).status, Status.FAIL)
        self.assertEqual(_cmake(self, build, github_job("ubuntu-latest", "cmake -B b -DENABLE_SANITIZERS=ON")), BOTH)
        self.assertEqual(_cmake(self, build.replace('"" OFF', '"" ON')), BOTH)

    def test_what_is_behind_an_option_no_ci_build_sets_is_named(self) -> None:
        """OpenStudio (upstream #772): the result names what is there, and the definition that would build it."""
        build = (
            'option(ENABLE_ASAN "" OFF)\noption(SKIP_UBSAN "" ON)\n'
            "if(ENABLE_ASAN)\n  add_compile_options(-fsanitize=address)\n  add_link_options(-fsanitize=address)\n"
            "endif()\nif(NOT SKIP_UBSAN)\n  add_compile_options(-fsanitize=undefined)\nendif()\n"
        )
        unset = "which no CI build is configured with"
        asan = f"AddressSanitizer is set in CMakeLists.txt only with -DENABLE_ASAN=ON, {unset}"
        ubsan = f"UndefinedBehaviorSanitizer is set in CMakeLists.txt only with -DSKIP_UBSAN=OFF, {unset}"
        self.assertEqual(_cmake(self, build), NONE.with_details(asan, ubsan))
        partly = _cmake(self, build, github_job("ubuntu-latest", "cmake -B b -DENABLE_ASAN=ON"))
        missing = "UndefinedBehaviorSanitizer"
        expected = Result.warned(
            f"missing sanitizers: {missing}", "found AddressSanitizer", f"enable {missing}", ubsan, cause="core-only"
        )
        self.assertEqual(partly, expected)
        both = github_job("ubuntu-latest", "cmake -B b -DENABLE_ASAN=ON -DSKIP_UBSAN=OFF")
        self.assertEqual(_cmake(self, build, both), BOTH)
        # Behind two options: both definitions are given.
        nested = (
            'option(SANITIZE "" OFF)\noption(ASAN "" OFF)\nif(SANITIZE)\n  if(ASAN)\n'
            "    add_compile_options(-fsanitize=address,undefined)\n  endif()\nendif()\n"
        )
        details = tuple(
            f"{name} is set in CMakeLists.txt only with -DASAN=ON -DSANITIZE=ON, {unset}"
            for name in ("AddressSanitizer", "UndefinedBehaviorSanitizer")
        )
        self.assertEqual(_cmake(self, nested), NONE.with_details(*details))

    def test_one_sanitizer_warns_naming_the_other(self) -> None:
        self.assertEqual(
            _cmake(self, "add_compile_options(-fsanitize=address)\n"),
            Result.warned(
                "missing sanitizers: UndefinedBehaviorSanitizer",
                "found AddressSanitizer",
                "enable UndefinedBehaviorSanitizer",
                cause="core-only",
            ),
        )
        self.assertEqual(
            _cmake(self, "add_compile_options(/fsanitize=address)\n"),
            Result.warned(
                "missing sanitizers: UndefinedBehaviorSanitizer",
                "found AddressSanitizer",
                "enable UndefinedBehaviorSanitizer",
                cause="core-only",
            ),
        )
        self.assertEqual(
            _cmake(self, "add_compile_options(-fsanitize=undefined,thread)\n"),
            Result.warned(
                "missing sanitizers: AddressSanitizer",
                "found UndefinedBehaviorSanitizer, ThreadSanitizer",
                "enable AddressSanitizer",
                cause="core-only",
            ),
        )

    def test_the_fuzzer_alone_is_no_sanitizer(self) -> None:
        self.assertEqual(_cmake(self, "add_compile_options(-fsanitize=fuzzer)\n").status, Status.FAIL)
        self.assertEqual(_cmake(self, "add_compile_options(-fsanitize-address-use-after-scope)\n").status, Status.FAIL)

    def test_cmake_template_options_count_on_by_default_or_set_by_ci(self) -> None:
        defaults = 'option(ENABLE_SANITIZER_ADDRESS "" ON)\noption(ENABLE_SANITIZER_UNDEFINED_BEHAVIOR "" ON)\n'
        self.assertEqual(_cmake(self, defaults), BOTH)
        off = 'option(myproject_ENABLE_SANITIZER_ADDRESS "" OFF)\noption(myproject_ENABLE_SANITIZER_UNDEFINED "" OFF)\n'
        ci = github_job(
            "ubuntu-latest",
            "cmake -S . -B build -Dmyproject_ENABLE_SANITIZER_ADDRESS=ON "
            "-Dmyproject_ENABLE_SANITIZER_UNDEFINED:BOOL=TRUE",
        )
        self.assertEqual(_cmake(self, off, ci), BOTH)
        self.assertEqual(_cmake(self, off).status, Status.FAIL)

    def test_flags_on_the_ci_command_line_count(self) -> None:
        ci = github_job("ubuntu-latest", 'cmake -S . -B build -DCMAKE_CXX_FLAGS="-fsanitize=address,undefined"')
        self.assertEqual(_cmake(self, "", ci), BOTH)
        ci = github_job("ubuntu-latest", "cmake -S . -B build", "cmake --build build")
        self.assertEqual(_cmake(self, "", ci), NONE)

    def test_meson_b_sanitize_in_the_build_or_on_the_command_line(self) -> None:
        def meson(default_options: str, ci: dict[str, str] | None = None) -> Result:
            build = f"project('app', 'cpp'{default_options})\n"
            return run_in_layout(self, "Meson C++", sanitizers, {"meson.build": build, **(ci or {})})

        self.assertEqual(meson(", default_options: ['b_sanitize=address,undefined']"), BOTH)
        self.assertEqual(meson("", github_job("ubuntu-latest", "meson setup b -Db_sanitize=address,undefined")), BOTH)
        self.assertEqual(
            meson(", default_options: ['b_sanitize=address']"),
            Result.warned(
                "missing sanitizers: UndefinedBehaviorSanitizer",
                "found AddressSanitizer",
                "enable UndefinedBehaviorSanitizer",
                cause="core-only",
            ),
        )
        self.assertEqual(meson("").status, Status.FAIL)


TSAN_ALONE = Result.warned(
    "missing sanitizers: AddressSanitizer, UndefinedBehaviorSanitizer",
    "found ThreadSanitizer",
    "enable AddressSanitizer, UndefinedBehaviorSanitizer",
    cause="core-only",
)
NO_TSAN = Result.warned(
    "missing sanitizers: ThreadSanitizer",
    "found AddressSanitizer, UndefinedBehaviorSanitizer",
    "enable ThreadSanitizer",
    TSAN_HINT,
    cause="core-only",
)
ALL_THREE = Result.passed("sanitizers are enabled: AddressSanitizer, UndefinedBehaviorSanitizer, ThreadSanitizer")
ASAN_UBSAN = "add_compile_options(-fsanitize=address,undefined)\n"


class ThreadSanitizerTests(unittest.TestCase):
    """docs/rules.md section 2 (#660): ThreadSanitizer alone meets the core; units whose build files show threads also
    need it in the rest."""

    def test_thread_sanitizer_alone_warns(self) -> None:
        tsan_job = github_job("ubuntu-latest", 'cmake -B tsan -DCMAKE_CXX_FLAGS="-fsanitize=thread"')
        for build, ci in (
            ("add_compile_options(-fsanitize=thread)\n", None),
            ('option(myproject_ENABLE_SANITIZER_THREAD "" ON)\n', None),
            ("", tsan_job),
        ):
            with self.subTest(build=build, ci=ci):
                self.assertEqual(_cmake(self, build, ci), TSAN_ALONE)

    def test_a_unit_without_threads_passes_without_it(self) -> None:
        self.assertEqual(_cmake(self, ASAN_UBSAN), BOTH)
        self.assertEqual(_cmake(self, ASAN_UBSAN + "add_compile_options(-fsanitize=thread)\n"), ALL_THREE)

    def test_cmake_threads_need_it_beside_asan_and_ubsan(self) -> None:
        for threads in (
            "find_package(Threads REQUIRED)\n",
            "target_link_libraries(app PRIVATE Threads::Threads)\n",
            "target_link_libraries(app PRIVATE ${CMAKE_THREAD_LIBS_INIT})\n",
            "link_libraries(pthread)\n",
            "target_link_libraries(app PRIVATE -pthread)\n",
            "add_compile_options(-pthread)\n",
        ):
            with self.subTest(threads=threads):
                self.assertEqual(_cmake(self, ASAN_UBSAN + threads), NO_TSAN)
        ci = github_job("ubuntu-latest", "cmake -B tsan -Dmyproject_ENABLE_SANITIZER_THREAD=ON")
        self.assertEqual(_cmake(self, ASAN_UBSAN + "find_package(Threads)\n", ci), ALL_THREE)

    def test_a_marker_counts_for_the_unit_its_build_file_is_in(self) -> None:
        """Only a kind `policy/threads.toml` lists is a marker."""

        def use(path: str, kind: str) -> BuildUse:
            return BuildUse(origin=Origin(path=path), build_system="CMake", kind=kind, name="Threads")

        units = (
            Unit(origin=Origin(path=path), build_systems=("CMake",), languages=frozenset()) for path in (".", "lib")
        )
        facts = Facts((*units, use("lib/CMakeLists.txt", "package"), use("CMakeLists.txt", "target")))
        self.assertEqual([threaded(facts, ("C++", unit)) for unit in (".", "lib")], [False, True])

    def test_threads_only_where_no_toolchain_runs_it_do_not_ask_for_it(self) -> None:
        """A thread marker asks for TSan only where its condition allows a toolchain that can run it (#709,
        cmake_template's `-pthread` in `if(EMSCRIPTEN)`)."""
        for condition, expected in (
            ("EMSCRIPTEN", BOTH),
            ("MSVC", BOTH),
            ("WIN32", BOTH),
            ("APPLE", NO_TSAN),
            ("NOT EMSCRIPTEN", NO_TSAN),
        ):
            for threads in ("add_compile_options(-pthread)\n", "find_package(Threads)\n"):
                with self.subTest(condition=condition, threads=threads):
                    self.assertEqual(_cmake(self, f"{ASAN_UBSAN}if({condition})\n{threads}endif()\n"), expected)

    def test_a_meson_threads_dependency_only_for_emscripten_does_not_ask_for_it(self) -> None:
        build = (
            "project('app', 'cpp', default_options: ['b_sanitize=address,undefined'])\n"
            "if host_machine.system() == 'emscripten'\n  t = dependency('threads')\nendif\n"
        )
        self.assertEqual(run_in_layout(self, "Meson C++", sanitizers, {"meson.build": build}), BOTH)

    def test_threads_with_no_sanitizer_name_all_three(self) -> None:
        result = _cmake(self, "find_package(Threads)\n")
        self.assertEqual(
            result.message, "no sanitizers found; enable AddressSanitizer, UndefinedBehaviorSanitizer, ThreadSanitizer"
        )
        self.assertEqual(result.details[-1], TSAN_HINT)

    def test_meson_threads_dependency_needs_it(self) -> None:
        build = "project('app', 'cpp', default_options: ['b_sanitize=address,undefined'])\nt = dependency('threads')\n"
        self.assertEqual(run_in_layout(self, "Meson C++", sanitizers, {"meson.build": build}), NO_TSAN)
        ci = github_job("ubuntu-latest", "meson setup tsan -Db_sanitize=thread")
        result = run_in_layout(self, "Meson C++", sanitizers, {"meson.build": build, **ci})
        self.assertEqual(result, ALL_THREE)

    def test_bazel_linkopts_with_pthread_need_it(self) -> None:
        files = {
            "MODULE.bazel": 'module(name = "app")\n',
            "BUILD.bazel": 'cc_binary(name = "app", srcs = ["app.cc"], linkopts = ["-pthread"])\n',
            "app.cc": "int main() { return 0; }\n",
        }
        asan = github_job(
            "ubuntu-latest", "bazel test --copt=-fsanitize=address,undefined --linkopt=-fsanitize=address //..."
        )
        with temp_project({**files, **asan}) as root:
            self.assertEqual(sanitizers.run(make_context(root)).message, "missing sanitizers: ThreadSanitizer")
        files["BUILD.bazel"] = files["BUILD.bazel"].replace('"-pthread"', '"-lm"')
        with temp_project({**files, **asan}) as root:
            self.assertEqual(sanitizers.run(make_context(root)).status, Status.PASS)

    def test_only_the_unit_with_threads_needs_it(self) -> None:
        files = {
            "CMakeLists.txt": "project(a LANGUAGES CXX)\nfind_package(Threads)\n" + ASAN_UBSAN,
            "a.cpp": "int a() { return 1; }\n",
            "tools/meson.build": "project('b', 'cpp', default_options: ['b_sanitize=address,undefined'])\n",
            "tools/b.cpp": "int b() { return 1; }\n",
        }
        with temp_project(files) as root:
            result = sanitizers.run(make_context(root))
        statuses = {place.unit: place.result.status for place in result.places}
        self.assertEqual(statuses, {".": Status.WARN, "tools": Status.PASS})

    def test_an_unsettled_tsan_run_leaves_a_unit_without_threads_known(self) -> None:
        """A TSan run CI may skip could only meet what is not asked there: no unknown (UNKNOWN is for doubts that could
        change the answer)."""
        step = {"if": "vars.TSAN == 'true'", "run": 'cmake -B t -DCMAKE_CXX_FLAGS="-fsanitize=thread"'}
        workflow = {"on": "pull_request", "jobs": {"tsan": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        ci = {".github/workflows/tsan.yml": json.dumps(workflow)}
        ubsan = "add_compile_options(-fsanitize=undefined)\n"
        self.assertEqual(_cmake(self, ubsan, ci).status, Status.WARN)
        self.assertEqual(_cmake(self, ubsan + "find_package(Threads)\n", ci).status, Status.UNKNOWN)
        allowed = _cmake(self, ubsan + "find_package(Threads)\n", ci, Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.WARN)

    def test_a_bazelrc_config_turning_tsan_on_counts(self) -> None:
        files = {
            "MODULE.bazel": 'module(name = "app")\n',
            "BUILD.bazel": 'cc_binary(name = "app", srcs = ["app.cc"])\n',
            "app.cc": "int main() { return 0; }\n",
            ".bazelrc": "build:tsan --copt=-fsanitize=thread --linkopt=-fsanitize=thread\n",
            **github_job("ubuntu-latest", "bazel test --config=tsan //..."),
        }
        with temp_project(files) as root:
            self.assertEqual(sanitizers.run(make_context(root)), TSAN_ALONE)


class MemorySanitizerTests(unittest.TestCase):
    """docs/rules.md section 2: MSan alone meets the core (WARN); it is no memory checker for the rest."""

    def test_memory_sanitizer_alone_warns(self) -> None:
        msan_alone = Result.warned(
            "missing sanitizers: AddressSanitizer, UndefinedBehaviorSanitizer",
            "found MemorySanitizer",
            "enable AddressSanitizer, UndefinedBehaviorSanitizer",
            cause="core-only",
        )
        for build, ci in (
            ("add_compile_options(-fsanitize=memory)\n", None),
            ('option(myproject_ENABLE_SANITIZER_MEMORY "" ON)\n', None),
            ("", github_job("ubuntu-latest", 'cmake -B m -DCMAKE_CXX_FLAGS="-fsanitize=memory"')),
        ):
            with self.subTest(build=build, ci=ci):
                self.assertEqual(_cmake(self, build, ci), msan_alone)
        build = "project('app', 'cpp', default_options: ['b_sanitize=memory'])\n"
        self.assertEqual(run_in_layout(self, "Meson C++", sanitizers, {"meson.build": build}), msan_alone)

    def test_memory_sanitizer_does_not_stand_in_for_asan(self) -> None:
        self.assertEqual(
            _cmake(self, "add_compile_options(-fsanitize=memory,undefined)\n"),
            Result.warned(
                "missing sanitizers: AddressSanitizer",
                "found UndefinedBehaviorSanitizer, MemorySanitizer",
                "enable AddressSanitizer",
                cause="core-only",
            ),
        )

    def test_it_is_never_asked_for(self) -> None:
        self.assertEqual(_cmake(self, ASAN_UBSAN), BOTH)
        self.assertEqual(_cmake(self, "").message, NONE.message)


class ValgrindTests(unittest.TestCase):
    """Valgrind's memcheck in CI before merge finds memory errors, as ASan does, but not undefined behaviour."""

    def test_valgrind_alone_warns_that_nothing_checks_undefined_behaviour(self) -> None:
        for line in (
            "valgrind --error-exitcode=1 ./build/tests",
            "ctest --test-dir build -T memcheck",
            "ctest --test-dir build -T MemCheck",
            "ctest --test-action=memcheck",
            "meson test -C b --wrapper 'valgrind --error-exitcode=1'",
            "valgrind --tool=memcheck --error-exitcode 1 ./t",
            "meson test -C b --wrap 'valgrind --error-exitcode=1'",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    _cmake(self, "", github_job("ubuntu-latest", line)),
                    Result.warned(
                        "missing sanitizers: UndefinedBehaviorSanitizer",
                        "found valgrind memcheck",
                        "enable UndefinedBehaviorSanitizer",
                        cause="core-only",
                    ),
                )

    def test_valgrind_without_an_error_exit_code_cannot_fail_ci(self) -> None:
        """valgrind exits with the program's own status unless `--error-exitcode` is given: it only reports (#820)."""
        for line in (
            "valgrind ./build/tests",
            "valgrind --tool=memcheck ./t",
            "meson test -C b --wrapper valgrind",
            "valgrind --tool=helgrind --error-exitcode=1 ./t",  # another tool: no memory check
        ):
            with self.subTest(line=line):
                self.assertEqual(_cmake(self, "", github_job("ubuntu-latest", line)).status, Status.FAIL)

    def test_why_valgrind_only_reports(self) -> None:
        why = "valgrind exits with the program's own status, not on memory errors, without --error-exitcode"
        self.assertEqual(reports_only(("valgrind", "./t")), why)
        self.assertEqual(reports_only(("valgrind", "--error-exitcode=x=1", "./t")), "")
        self.assertEqual(reports_only(("make", "test")), "")

    def test_ctest_s_dashboard_names_for_the_memory_check_count_as_its_action_does(self) -> None:
        """seasocks runs `ctest -D ExperimentalMemCheck` (upstream #732): `<Model>MemCheck`, its alias `<Model>Purify`,
        `MemoryCheck` and `NightlyMemoryCheck` run the step `-T memcheck` runs."""
        for dashboard in (
            "-D ExperimentalMemCheck -j2",
            "-DNightlyMemCheck",
            "--dashboard ContinuousMemCheck",
            "--dashboard=ExperimentalPurify",
            "-D MemoryCheck",
            "-D NightlyMemoryCheck",
        ):
            with self.subTest(dashboard=dashboard):
                found = _cmake(self, "", github_job("ubuntu-latest", f"ctest {dashboard}"))
                self.assertEqual((found.status, found.details[0]), (Status.WARN, "found valgrind memcheck"))

    def test_other_dashboards_and_script_variables_check_no_memory(self) -> None:
        # `-D <name>=<value>` defines a variable for a CTest script; the other dashboards build, test or submit.
        for words in (
            "-D ExperimentalTest",
            "-D Experimental",
            "-DMEMCHECK=ExperimentalMemCheck",
            "-D NightlyMemCheckX",
            # A test name or label `memcheck` selects tests; only `-T` runs the memory check (#836).
            "-R memcheck",
            "-L memcheck",
            "--tests-regex memcheck",
        ):
            with self.subTest(words=words):
                self.assertEqual(_cmake(self, "", github_job("ubuntu-latest", f"ctest {words}")), NONE)

    def test_ctest_s_memory_checker_found_as_valgrind_behind_an_option_counts(self) -> None:
        """cJSON: `if(ENABLE_VALGRIND)` finds valgrind as CTest's MEMORYCHECK_COMMAND and runs the tests under it."""
        build = (
            'option(ENABLE_VALGRIND "" OFF)\nif(ENABLE_VALGRIND)\n  find_program(MEMORYCHECK_COMMAND valgrind)\n'
            "endif()\n"
        )
        ci = github_job("ubuntu-latest", "cmake -B b -DENABLE_VALGRIND=ON")
        self.assertEqual(_cmake(self, build, ci).details[0], "found valgrind memcheck")
        unset = _cmake(self, build, github_job("ubuntu-latest", "cmake -B b"))
        said = (
            "AddressSanitizer is set in CMakeLists.txt only with -DENABLE_VALGRIND=ON, which no CI build is configured "
            "with"
        )
        self.assertEqual((unset.status, unset.details[1]), (Status.FAIL, said))
        for other in ("find_program(CLANG_TIDY clang-tidy)\n", "find_program(VALGRIND valgrind)\n"):
            with self.subTest(other=other):
                self.assertEqual(_cmake(self, other, ci).status, Status.FAIL)

    def test_valgrind_and_ubsan_pass(self) -> None:
        ci = github_job(
            "ubuntu-latest", 'cmake -B b -DCMAKE_CXX_FLAGS="-fsanitize=undefined"', "valgrind --error-exitcode=1 ./b/t"
        )
        self.assertEqual(_cmake(self, "", ci).status, Status.PASS)

    def test_other_valgrind_tools_check_nothing(self) -> None:
        self.assertEqual(_cmake(self, "", github_job("ubuntu-latest", "valgrind --tool=callgrind ./t")), NONE)


class FuzzedTests(unittest.TestCase):
    """Ground-truth rule 8: fuzzers run under ASan and UBSan before merge warn: only what the fuzz targets reach."""

    _RUN = "google/clusterfuzzlite/actions/run_fuzzers@v1"

    _TARGET: ClassVar[dict[str, str]] = {
        "fuzz/json.cpp": 'extern "C" int LLVMFuzzerTestOneInput(const char*, unsigned long) { return 0; }\n'
    }

    def _fuzzed(self, *sanitizers: str, build: str = "") -> Result:
        steps = [{"uses": self._RUN, "with": {"sanitizer": found}} for found in sanitizers]
        workflow = {"on": "pull_request", "jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": steps}}}
        ci = {".github/workflows/fuzz.yml": json.dumps(workflow), **self._TARGET}
        return _cmake(self, build, ci)

    def test_sanitizers_only_in_fuzzing_beside_a_job_not_read_is_unknown(self) -> None:
        """The job may run the tests under them (docs/rules.md section 1, rule 2)."""
        steps = [{"uses": self._RUN, "with": {"sanitizer": found}} for found in ("address", "undefined")]
        jobs = {
            "fuzz": {"runs-on": "ubuntu-latest", "steps": steps},
            "other": {"runs-on": "ubuntu-latest", "steps": [{"run": "${{ inputs.tests }}"}]},
        }
        ci = {".github/workflows/fuzz.yml": json.dumps({"on": "pull_request", "jobs": jobs}), **self._TARGET}
        result = _cmake(self, "", ci)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(result.message.startswith("whether sanitizers run beyond the ClusterFuzzLite fuzz targets"))
        self.assertEqual(_cmake(self, "", ci, Options(allow_unknown=True)).status, Status.WARN)

    def test_both_sanitizers_only_in_fuzzing_warn(self) -> None:
        self.assertEqual(
            self._fuzzed("address", "undefined"),
            Result.warned(
                "sanitizers run only in the ClusterFuzzLite fuzz targets: only what they reach is checked",
                "run the tests under -fsanitize=address,undefined too",
                cause="fuzz-only-sanitizer",
            ),
        )

    def test_each_runner_of_the_fuzz_targets_is_named(self) -> None:
        cifuzz = "google/oss-fuzz/infra/cifuzz/actions/run_fuzzers@master"
        steps = [
            {"uses": self._RUN, "with": {"sanitizer": "address"}},
            {"uses": cifuzz, "with": {"sanitizer": "undefined"}},
        ]
        workflow = {"on": "pull_request", "jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": steps}}}
        result = _cmake(self, "", {".github/workflows/fuzz.yml": json.dumps(workflow), **self._TARGET})
        runners = "ClusterFuzzLite fuzz targets and CIFuzz fuzz targets"
        self.assertEqual(result.message, f"sanitizers run only in the {runners}: only what they reach is checked")

    def test_fuzz_targets_reach_only_their_own_language(self) -> None:
        workflow = {
            "on": "pull_request",
            "jobs": {
                "fuzz": {"runs-on": "ubuntu-latest", "steps": [{"uses": self._RUN, "with": {"sanitizer": "address"}}]}
            },
        }
        files = {
            "CMakeLists.txt": "project(p LANGUAGES C CXX)\nadd_executable(m main.c)\nadd_library(l lib.cpp)\n",
            "lib.cpp": "int one() { return 1; }\n",
            "main.c": "int main(void) { return 0; }\n",
            **self._TARGET,
        }
        files[".github/workflows/fuzz.yml"] = json.dumps(workflow)
        with temp_project(files) as root:
            result = sanitizers.run(make_context(root))
        statuses = {place.ecosystem: place.result.status for place in result.places}
        self.assertEqual((statuses.get("C"), statuses.get("C++")), (Status.FAIL, Status.WARN))

    def test_the_tests_under_sanitizers_too_pass(self) -> None:
        self.assertEqual(
            self._fuzzed("address", "undefined", build="add_compile_options(-fsanitize=address,undefined)\n"), BOTH
        )


class RustSanitizersTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, sanitizers, files, RUST)

    def test_miri_passes_and_nothing_fails(self) -> None:
        self.assertEqual(self._run(dict(WELL_CONFIGURED_RUST)).status, Status.PASS)
        for line, found in (
            ("cargo +nightly miri test", "cargo miri test"),
            ("cargo miri nextest run", "cargo miri test"),
        ):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result, Result.passed(f"sanitizers run in CI: {found}"))
        result = self._run(github_job("ubuntu-latest", "cargo test"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message, "no sanitizer runs in CI; run cargo +nightly miri test or build with -Zsanitizer=address"
        )


class RustSanitizerReachTests(unittest.TestCase):
    """Miri is the rest, `-Zsanitizer` alone the core; each counts where its run or Cargo configuration reaches
    (docs/rules.md sections 2 and 4, #902)."""

    PACKAGES: ClassVar[dict[str, str]] = {
        "Cargo.toml": '[workspace]\nmembers = ["one", "two"]\n',
        "one/Cargo.toml": '[package]\nname = "one-crate"\n',
        "two/Cargo.toml": '[package]\nname = "two-crate"\n',
        "one/src/lib.rs": "",
        "two/src/lib.rs": "",
    }

    def _units(self, *steps: str, **files: str) -> dict[str, Status]:
        with temp_project({**self.PACKAGES, **files, **github_job("ubuntu-latest", *steps)}) as root:
            result = sanitizers.run(make_context(root))
        return {place.unit: place.result.status for place in result.places}

    def test_a_miri_run_counts_for_the_packages_it_tests(self) -> None:
        runs = (
            "cargo +nightly miri test -p one-crate",
            "cd one && cargo miri test",
            "cargo miri test --package two-crate",
        )
        found = [self._units(line) for line in runs]
        expected = [{"one": Status.PASS, "two": Status.FAIL}] * 2 + [{"one": Status.FAIL, "two": Status.PASS}]
        self.assertEqual(found, expected)

    def test_a_miri_run_of_other_packages_counts_nowhere(self) -> None:
        runs = ("cargo miri test -p serde", "cargo miri test -p 'tw*'", "cargo miri test -p serde -p two-crate")
        found = [self._units(line) for line in runs]
        expected = [{"one": Status.FAIL, "two": Status.FAIL}] + [{"one": Status.FAIL, "two": Status.PASS}] * 2
        self.assertEqual(found, expected)

    def test_another_command_s_run_of_other_packages_takes_nothing_from_miri(self) -> None:
        found = self._units("cargo miri run", "cargo test -p serde")
        self.assertEqual(found, {"one": Status.PASS, "two": Status.PASS})

    def test_a_miri_run_of_the_workspace_counts_everywhere(self) -> None:
        self.assertEqual(self._units("cargo miri test"), {"one": Status.PASS, "two": Status.PASS})

    def test_a_sanitizer_in_cargo_configuration_reaches_everything_below_it(self) -> None:
        config = {".cargo/config.toml": '[build]\nrustflags = ["-Zsanitizer=address"]\n'}
        found = [self._units(line, **config) for line in ("cargo +nightly test", "cargo fmt --check")]
        self.assertEqual(found, [{"one": Status.WARN, "two": Status.WARN}] * 2)

    def test_a_sanitizer_alone_is_the_core(self) -> None:
        line = "RUSTFLAGS=-Zsanitizer=address cargo +nightly test --target x86_64-unknown-linux-gnu"
        result = run_as(self, sanitizers, github_job("ubuntu-latest", line), RUST)
        self.assertEqual((result.status, result.causes), (Status.WARN, ("core-only",)))


_CGO_FILE = 'package a\n\nimport "C"\n'
_GO_UNITS = {
    "a/go.mod": "module example.com/a\n\ngo 1.22\n",
    "a/a.go": _CGO_FILE,
    "b/go.mod": "module example.com/b\n\ngo 1.22\n",
    "b/b.go": "package b\n",
}


class GoSanitizersTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, sanitizers, files, GO)

    def test_the_race_detector_passes_and_nothing_fails(self) -> None:
        self.assertEqual(self._run(dict(WELL_CONFIGURED_GO)).status, Status.PASS)
        for line in ("go test -race ./...", "gotestsum -- -race ./...", "go test -v -race -count=1 ./..."):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result, Result.passed("sanitizers run in CI: go test -race"))
        result = self._run(github_job("ubuntu-latest", "go test ./..."))
        self.assertEqual(
            result,
            Result.failed(
                "no sanitizer runs in CI; run go test -race",
                "run go test -race (the race detector) in CI, and go test -asan where there is cgo code",
            ),
        )

    def test_another_sanitizer_alone_warns_for_the_race_detector(self) -> None:
        """docs/rules.md section 2: any one is the core, -race the rest."""
        for line in ("go test -asan ./...", "go test -msan ./..."):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result.status, Status.WARN)
                self.assertEqual(result.message, "missing sanitizers: go test -race")

    def test_cgo_code_asks_for_asan_too(self) -> None:
        for source in ('import "C"\n', 'import (\n\t"fmt"\n\t"C" // the C library\n)\n'):
            cgo_code = {"cgo.go": f"package m\n\n// int one() {{ return 1; }}\n{source}"}
            with self.subTest(source=source):
                result = self._run({**cgo_code, **github_job("ubuntu-latest", "go test -race ./...")})
                self.assertEqual((result.status, result.message), (Status.WARN, "missing sanitizers: go test -asan"))
                # -race and -asan cannot be one run.
                both = github_job("ubuntu-latest", "go test -race ./...", "go test -asan ./...")
                self.assertEqual(self._run({**cgo_code, **both}).status, Status.PASS)
        # A string holding "C", or a comment naming it, is no cgo import.
        text = {"s.go": 'package m\n\nvar s = []string{\n\t"C",\n}\n// import "C" is cgo\n'}
        self.assertEqual(self._run({**text, **github_job("ubuntu-latest", "go test -race ./...")}).status, Status.PASS)

    def test_only_a_unit_with_its_own_cgo_code_is_asked(self) -> None:
        steps = github_job("ubuntu-latest", "cd a && go test -race ./...", "cd b && go test -race ./...")
        with temp_project({**_GO_UNITS, **steps}) as root:
            result = run_check(sanitizers, make_context(root))
        self.assertEqual(
            (result.status, result.message),
            (Status.WARN, "a: missing sanitizers: go test -asan; b: sanitizers run in CI: go test -race"),
        )
        # Each file with cgo code is read, and asked anywhere when no unit is.
        facts = project_facts({**_GO_UNITS, "a/b.go": _CGO_FILE})
        found = [(s.origin.path, s.key, s.value) for s in facts.where(Setting, tool="cgo")]
        self.assertEqual(found, [("a/a.go", "import C", True), ("a/b.go", "import C", True)])
        self.assertEqual((cgo(facts, None), cgo(facts, ("Go", "a")), cgo(facts, ("Go", "b"))), (True, True, False))
        module = _GO_UNITS["b/go.mod"]
        self.assertFalse(cgo(project_facts({"go.mod": module, "b.go": "package b\n"}), None))
        # Not vendored, third-party, test data or example code.
        others = {f"{folder}/c.go": _CGO_FILE for folder in ("vendor/x", "third_party/y", "testdata", "examples/e")}
        self.assertFalse(cgo(project_facts({**others, "go.mod": module, "a.go": "package b\n"}), None))
