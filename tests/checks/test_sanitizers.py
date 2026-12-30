"""The sanitizers check: C and C++ build with ASan and UBSan in some configuration, and TSan where threads are used
(one warns, none fails); Rust
runs Miri or builds with -Zsanitizer; Go runs the race detector."""

from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace
from typing import ClassVar

from emptyproof.build_configurations import UNNAMED
from emptyproof.c_family.sanitizers import ASAN, MSAN, TSAN, TSAN_HINT, UBSAN, _also, _configured, _settings, threaded
from emptyproof.checks.sanitizers import _beside, sanitizers
from emptyproof.core import Options, Result, Status
from emptyproof.ecosystems import C_FAMILY
from emptyproof.ecosystems.go import GO, cgo
from emptyproof.ecosystems.rust import RUST
from emptyproof.facts import Facts, Origin, Setting
from emptyproof.facts.build import BuildUse
from emptyproof.facts.practices import Evidence
from emptyproof.facts.structure import Unit
from emptyproof.facts.tools import reports_only
from emptyproof.questions.sanitizers import (
    PlatformCode,
    _supported,
    platform_code,
    sanitizer_answers,
    sanitizer_names,
)
from emptyproof.runner import run_check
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
    workflow_steps,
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
    """`_configured`, `_settings` and `_also` run when their module loads, before any test: called here."""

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

    def test_what_else_meets_each_sanitizer(self) -> None:
        """Fuzz targets for ASan and UBSan, and valgrind for ASan alone."""
        fuzz = [{"uses": FuzzedTests.RUN, "with": {"sanitizer": name}} for name in ("address", "undefined")]
        facts = project_facts({**workflow_steps(*fuzz, "valgrind --error-exitcode=1 ./app"), **FuzzedTests.TARGET})
        shown = {
            flag.name: [evidence.shown for found in _also(flag) for evidence in found(facts, None)]
            for flag in (ASAN, UBSAN, TSAN, MSAN)
        }
        fuzzed = "ClusterFuzzLite fuzz targets"
        expected = {ASAN.name: [fuzzed, "valgrind memcheck"], UBSAN.name: [fuzzed], TSAN.name: [], MSAN.name: []}
        self.assertEqual(shown, expected)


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
        on = build.replace('"" OFF', '"" ON')
        self.assertEqual(_cmake(self, on), BOTH)
        off_in_ci = github_job("ubuntu-latest", "cmake -B b -DENABLE_SANITIZERS=OFF")
        self.assertEqual(_cmake(self, on, off_in_ci).status, Status.FAIL)

    def test_behind_a_cache_variable_counts_as_behind_an_option(self) -> None:
        """Upstream #996: `set(X OFF CACHE BOOL "")` is the switch `option(X "" OFF)` is."""
        build = 'set(SAN OFF CACHE BOOL "")\nif(SAN)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n'
        self.assertEqual(_cmake(self, build).status, Status.FAIL)
        self.assertEqual(_cmake(self, build, github_job("ubuntu-latest", "cmake -B b -DSAN=ON")), BOTH)
        on = build.replace("SAN OFF", "SAN ON")
        self.assertEqual(_cmake(self, on), BOTH)
        self.assertEqual(_cmake(self, on, github_job("ubuntu-latest", "cmake -B b -DSAN=OFF")).status, Status.FAIL)

    def test_a_switch_with_defaults_that_disagree_is_on_where_one_is(self) -> None:
        """A default set per platform (`if(LINUX) … ON else() … OFF`) is on in some build: no last read wins."""
        flags = "if(SAN)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
        for on, off in (
            ('set(SAN ON CACHE BOOL "")', 'set(SAN OFF CACHE BOOL "")'),
            ('option(SAN "" ON)', 'option(SAN "" OFF)'),
        ):
            for first, second in ((on, off), (off, on)):
                build = f"if(LINUX)\n  {first}\nelse()\n  {second}\nendif()\n" + flags
                self.assertEqual(_cmake(self, build), BOTH, build)

    def test_an_option_whose_default_is_no_constant_is_off(self) -> None:
        build = 'option(SAN "" maybe)\nif(SAN)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n'
        self.assertEqual(_cmake(self, build).status, Status.FAIL)

    def test_another_build_systems_option_is_no_cmake_switch(self) -> None:
        build = "if(SAN)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
        meson = {
            "meson.build": "project('shop', 'cpp')\n",
            "meson_options.txt": "option('SAN', type: 'boolean', value: false)\n",
        }
        self.assertEqual(_cmake(self, build, meson), BOTH)

    def test_a_cache_variable_that_is_neither_on_nor_off_is_no_switch(self) -> None:
        """A cache variable holding other text is true to `if()`; what it is behind counts as before."""
        build = (
            'set(SAN "asan" CACHE STRING "")\nif(SAN)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n'
        )
        self.assertEqual(_cmake(self, build), BOTH)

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


class PlatformOnlyCodeTests(unittest.TestCase):
    """Code the build adds only on some platforms is judged by the sanitizers its toolchains support, run by CI jobs on
    those platforms (docs/rules.md, Sanitizers, #694)."""

    WINDOWS = "add_executable(app src/main.cpp)\nif(WIN32)\n  target_sources(app PRIVATE src/win32.cpp)\nendif()\n"
    SANITIZED = (
        "if(MSVC)\n  add_compile_options(/fsanitize=address)\n"
        "else()\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
    )
    BUILD = "cmake -B build && cmake --build build"
    UNREACHED = Result.failed(
        f"{BOTH.message}; code only windows builds (src/win32.cpp): no sanitizer run reaches it",
        "run a sanitizer in a CI job on windows",
    )

    def _run(self, build: str, runners: list[str], files: dict[str, str] | None = None) -> Result:
        ci = github_job("${{ matrix.os }}", self.BUILD, matrix={"os": runners})
        return _cmake(self, build, {"src/win32.cpp": "", **(files or {}), **ci})

    def test_what_is_found_of_platform_code_is_said_after_the_rest_with_both_s_details_and_notes(self) -> None:
        rest = replace(Result.warned("rest", "rest detail", cause="core-only"), notes=("rest note",))
        for found, status, message, details in (
            # No worse: a detail of the rest.
            (
                Result.warned("found", "found detail", cause="core-only"),
                Status.WARN,
                "rest",
                ("rest detail", "found", "found detail"),
            ),
            # Worse: said after it.
            (Result.failed("found", "found detail"), Status.FAIL, "rest; found", ("rest detail", "found detail")),
        ):
            with self.subTest(status=found.status):
                beside = _beside(rest, replace(found, notes=("found note",)), 0.5)
                self.assertEqual(
                    (beside.status, beside.message, beside.details, beside.notes),
                    (status, message, details, ("rest note", "found note")),
                )

    def test_code_no_sanitizer_run_reaches_fails(self) -> None:
        self.assertEqual(self._run(self.SANITIZED + self.WINDOWS, ["ubuntu-latest"]), self.UNREACHED)

    def test_only_the_code_no_run_reaches_is_absent(self) -> None:
        """#694: the shared code the sanitizers reach keeps its lines; only the Windows-only file's are absent."""
        code = {"src/main.cpp": "int a;\n" * 30, "src/win32.cpp": "int b;\n" * 10}
        result = self._run(self.SANITIZED + self.WINDOWS, ["ubuntu-latest"], code)
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertEqual(dict(result.histogram), {(): 0.75, ("absent",): 0.25})

    def test_code_of_another_platform_no_job_runs_on_is_unknown(self) -> None:
        """#694: which toolchain builds FreeBSD-only (or bare-metal) code no job runs on is not known, nor what it
        supports: unknown, and with --allow-unknown skipped, saying so."""
        build = self.SANITIZED + (
            'add_executable(app src/main.cpp)\nif(CMAKE_SYSTEM_NAME STREQUAL "FreeBSD")\n'
            "  target_sources(app PRIVATE src/bsd.cpp)\nendif()\n"
        )
        result = self._run(build, ["ubuntu-latest"], {"src/bsd.cpp": ""})
        self.assertEqual(result.status, Status.UNKNOWN, result)
        self.assertIn("no CI job runs on other platforms", " ".join(result.details))
        self.assertIn(
            "whether a sanitizer run reaches the code only other platforms build (src/bsd.cpp)", result.message
        )
        ci = github_job("${{ matrix.os }}", self.BUILD, matrix={"os": ["ubuntu-latest"]})
        files = {"src/win32.cpp": "", "src/bsd.cpp": "", **ci}
        allowed = _cmake(self, build, files, Options(allow_unknown=True))
        skipped = "code only other platforms build (src/bsd.cpp): no CI job runs on them, so it is skipped"
        self.assertEqual(allowed, BOTH.noted(skipped))

    def test_a_job_on_its_platform_without_sanitizers_reaches_nothing(self) -> None:
        build = "if(NOT WIN32)\n  add_compile_options(-fsanitize=address,undefined)\nendif()\n" + self.WINDOWS
        self.assertEqual(self._run(build, ["ubuntu-latest", "windows-latest"]), self.UNREACHED)

    def test_reached_it_is_asked_only_what_its_toolchain_supports(self) -> None:
        """MSVC has ASan alone: the Windows job's ASan is all it is asked."""
        self.assertEqual(self._run(self.SANITIZED + self.WINDOWS, ["ubuntu-latest", "windows-latest"]), BOTH)

    def test_a_supported_sanitizer_not_run_on_its_platform_warns(self) -> None:
        build = (
            "if(APPLE)\n  add_compile_options(-fsanitize=address)\nelse()\n"
            "  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
            "add_executable(app src/main.cpp)\nif(APPLE)\n  target_sources(app PRIVATE src/mac.cpp)\nendif()\n"
        )
        result = self._run(build, ["ubuntu-latest", "macos-latest"], {"src/mac.cpp": ""})
        expected = Result.warned(
            f"{BOTH.message}; code only macos builds (src/mac.cpp) runs AddressSanitizer alone: "
            "UndefinedBehaviorSanitizer missing",
            "run UndefinedBehaviorSanitizer in a CI job on macos",
            cause="core-only",
        )
        self.assertEqual(result, expected)

    def test_code_whose_toolchain_runs_no_sanitizer_is_skipped_saying_so(self) -> None:
        build = self.SANITIZED + (
            'add_executable(app src/main.cpp)\nif(CMAKE_SYSTEM_NAME STREQUAL "Generic")\n'
            "  target_sources(app PRIVATE src/avr.cpp)\nendif()\n"
        )
        ci = github_job("${{ matrix.os }}", self.BUILD, matrix={"os": ["ubuntu-latest"]})
        files = {"src/win32.cpp": "", "src/avr.cpp": "", **ci}
        result = _cmake(self, build, files, Options(allow_unknown=True))
        skipped = "code only other platforms build (src/avr.cpp): no CI job runs on them, so it is skipped"
        self.assertEqual(result, BOTH.noted(skipped))

    def test_a_job_on_an_os_the_build_names_other_reaches_its_code(self) -> None:
        """#694: code only FreeBSD builds is the build's "other" platform: a FreeBSD job's sanitizers reach it."""
        build = self.SANITIZED + (
            'add_executable(app src/main.cpp)\nif(CMAKE_SYSTEM_NAME STREQUAL "FreeBSD")\n'
            "  target_sources(app PRIVATE src/bsd.cpp)\nendif()\n"
        )
        cirrus = f"task:\n  freebsd_instance:\n    image_family: freebsd-14-0\n  script: {self.BUILD}\n"
        files = {"src/bsd.cpp": "", ".cirrus.yml": cirrus, **github_job("ubuntu-latest", self.BUILD)}
        result = _cmake(self, build, {"src/win32.cpp": "", **files})
        self.assertEqual((result.status, result.notes), (Status.PASS, ()), result)
        # The FreeBSD job's clang runs AddressSanitizer alone: UndefinedBehaviorSanitizer is missing there.
        alone = cirrus.replace(self.BUILD, "cmake -B build -DCMAKE_CXX_FLAGS=-fsanitize=address && cmake --build build")
        unsanitized = build.replace(self.SANITIZED, "")
        result = _cmake(self, unsanitized, {"src/win32.cpp": "", "src/bsd.cpp": "", ".cirrus.yml": alone})
        alone = "code only other platforms build (src/bsd.cpp) runs AddressSanitizer alone"
        self.assertIn(f"{alone}: UndefinedBehaviorSanitizer missing", result.details)

    def test_a_note_is_kept_beside_worse_code(self) -> None:
        """#686: skipped code keeps its note when other code warns after it."""
        build = (
            "if(APPLE)\n  add_compile_options(-fsanitize=address)\nelse()\n"
            "  add_compile_options(-fsanitize=address,undefined)\nendif()\n"
            'add_executable(app src/main.cpp)\nif(CMAKE_SYSTEM_NAME STREQUAL "Generic")\n'
            "  target_sources(app PRIVATE src/avr.cpp)\nendif()\n"
            "if(APPLE)\n  target_sources(app PRIVATE src/mac.cpp)\nendif()\n"
        )
        ci = github_job("${{ matrix.os }}", self.BUILD, matrix={"os": ["ubuntu-latest", "macos-latest"]})
        files = {"src/win32.cpp": "", "src/avr.cpp": "", "src/mac.cpp": "", **ci}
        result = _cmake(self, build, files, Options(allow_unknown=True))
        self.assertEqual(result.status, Status.WARN, result)
        skipped = "code only other platforms build (src/avr.cpp): no CI job runs on them, so it is skipped"
        self.assertEqual(result.notes, (skipped,))

    def test_code_built_by_a_compiler_with_no_sanitizer_is_skipped_saying_so(self) -> None:
        """MinGW's GCC on Windows runs none."""
        ci = github_job("windows-latest", "cmake -B build -DCMAKE_CXX_COMPILER=g++ && cmake --build build")
        result = _cmake(self, self.SANITIZED + self.WINDOWS, {"src/win32.cpp": "", **ci})
        skipped = "code only windows builds (src/win32.cpp): no sanitizer runs on its toolchain, so it is skipped"
        self.assertIn(skipped, result.notes)

    def test_with_unknowns_allowed_a_sanitizer_run_on_an_unknown_os_leaves_the_code_unreached(self) -> None:
        ci = github_job("${{ matrix.os }}", self.BUILD, matrix={"os": ["ubuntu-latest", "self-hosted"]})
        files = {"src/win32.cpp": "", **ci}
        result = _cmake(self, self.SANITIZED + self.WINDOWS, files, Options(allow_unknown=True))
        self.assertEqual((result.status, result.message), (Status.FAIL, self.UNREACHED.message))

    def test_a_sanitizer_run_on_an_unknown_os_leaves_it_unknown(self) -> None:
        result = self._run(self.SANITIZED + self.WINDOWS, ["ubuntu-latest", "self-hosted"])
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("whether a sanitizer run reaches the code only windows builds", result.message)
        self.assertIn("not read: a CI job on an OS not known runs sanitizers", result.details)


class PlatformCodeAnswerTests(unittest.TestCase):
    """The answer's code only some platforms build (#694)."""

    WINDOWS = PlatformOnlyCodeTests.SANITIZED + PlatformOnlyCodeTests.WINDOWS

    def _code(self, files: dict[str, str], runners: list[str]) -> tuple[PlatformCode, ...]:
        ci = github_job("${{ matrix.os }}", PlatformOnlyCodeTests.BUILD, matrix={"os": runners})
        facts = project_facts({"src/main.cpp": "", **files, **ci})
        return platform_code("C++", ".", facts)

    def test_it_is_grouped_by_platform_with_its_toolchains_and_runs(self) -> None:
        build = (
            PROJECT + self.WINDOWS + "if(UNIX AND NOT APPLE)\n  target_sources(app PRIVATE src/linux.cpp)\nendif()\n"
        )
        files = {"CMakeLists.txt": build, "src/win32.cpp": "", "src/linux.cpp": ""}
        [windows, linux] = self._code(files, ["ubuntu-latest", "windows-latest"])
        self.assertEqual(
            windows,
            PlatformCode(
                platforms=frozenset({"windows"}),
                files=("src/win32.cpp",),
                supported=frozenset({"address"}),
                ran=frozenset({"address"}),
                missing=frozenset(),
                share=1.0,
            ),
        )
        self.assertEqual(
            (linux.files, linux.supported, linux.ran),
            (
                ("src/linux.cpp",),
                frozenset({"address", "undefined", "thread", "leak"}),
                frozenset({"address", "undefined"}),
            ),
        )

    def test_where_no_job_builds_any_compiler_may(self) -> None:
        [windows] = self._code({"CMakeLists.txt": PROJECT + self.WINDOWS, "src/win32.cpp": ""}, ["ubuntu-latest"])
        self.assertEqual(
            (windows.supported, windows.ran, windows.missing),
            ({"address", "undefined"}, frozenset(), {"address", "undefined"}),
        )

    def test_only_the_language_and_the_unit_asked(self) -> None:
        build = PROJECT.replace("CXX", "C CXX") + (
            "add_executable(app src/main.cpp)\nif(WIN32)\n"
            "  target_sources(app PRIVATE src/win32.c src/win32.cpp)\nendif()\n"
        )
        ci = github_job("windows-latest", PlatformOnlyCodeTests.BUILD)
        facts = project_facts(
            {"CMakeLists.txt": build, "src/main.cpp": "", "src/win32.c": "", "src/win32.cpp": "", **ci}
        )
        self.assertEqual([code.files for code in platform_code("C++", ".", facts)], [("src/win32.cpp",)])
        self.assertEqual([code.files for code in platform_code("C", ".", facts)], [("src/win32.c",)])
        self.assertEqual(platform_code("C++", "lib", facts), ())

    def test_each_unit_has_its_own_code_threads_and_lines(self) -> None:
        """A unit's code, the thread sanitizer its threads ask for and its share of the unit's product lines; test
        code is a line at least."""
        root = (
            PROJECT
            + self.WINDOWS.replace("WIN32", "APPLE")
            + "if(UNIX AND NOT APPLE)\n  target_sources(app PRIVATE tests/a_test.cpp tests/b_test.cpp)\nendif()\n"
        )
        lib = "project(lib CXX)\nfind_package(Threads)\nadd_library(l a.cpp)\n"
        lib += "if(APPLE)\n  target_sources(l PRIVATE mac.cpp)\nendif()\n"
        ci = github_job(
            "${{ matrix.os }}", PlatformOnlyCodeTests.BUILD, matrix={"os": ["macos-latest", "ubuntu-latest"]}
        )
        files = {"CMakeLists.txt": root, "lib/CMakeLists.txt": lib, "src/main.cpp": "a\nb\nc\n", "src/win32.cpp": "w\n"}
        tests = {"tests/a_test.cpp": "t\n", "tests/b_test.cpp": "t\n"}
        found = project_facts({**files, **tests, "lib/a.cpp": "1\n" * 9, "lib/mac.cpp": "x\n", **ci})
        facts = Facts((*found, Unit(origin=Origin(path="lib"), build_systems=("CMake",), languages=frozenset({"C++"}))))
        shown = [
            (code.files, code.missing, code.share)
            for unit in (".", "lib")
            for code in platform_code("C++", unit, facts)
        ]
        self.assertEqual(
            shown,
            [
                (("src/win32.cpp",), frozenset(), 0.25),
                (("tests/a_test.cpp", "tests/b_test.cpp"), frozenset(), 0.25),
                (("lib/mac.cpp",), {"thread"}, 0.1),
            ],
        )

    def test_a_file_several_targets_build_is_named_once(self) -> None:
        build = PROJECT + (
            "add_executable(app src/main.cpp)\nadd_executable(two src/main.cpp)\nif(APPLE)\n"
            "  target_sources(app PRIVATE src/mac.cpp)\n  target_sources(two PRIVATE src/mac.cpp)\nendif()\n"
        )
        [mac] = self._code({"CMakeLists.txt": build, "src/main.cpp": "m\n", "src/mac.cpp": "x\n"}, ["macos-latest"])
        self.assertEqual((mac.files, mac.share), (("src/mac.cpp",), 0.5))

    def test_sanitizers_switched_on_unnamed_miss_none_and_a_compiler_without_any_leaves_it_run(self) -> None:
        """Not `unrun`: that is code only other platforms build, with no job on them."""
        build = {"CMakeLists.txt": PROJECT + PlatformOnlyCodeTests.WINDOWS, "src/main.cpp": "", "src/win32.cpp": ""}
        for line, expected in (
            ("cmake -B build -DENABLE_SANITIZERS=ON", ({UNNAMED}, frozenset(), {"address"})),
            ("cmake -B build -DCMAKE_CXX_COMPILER=g++", (frozenset(), frozenset(), frozenset())),
        ):
            with self.subTest(line=line):
                facts = project_facts({**build, **github_job("windows-latest", f"{line} && cmake --build build")})
                [windows] = platform_code("C++", ".", facts)
                self.assertEqual((windows.ran, windows.missing, windows.supported), expected)
                self.assertFalse(windows.unrun)

    def test_code_emscripten_and_another_platform_build_is_reached_by_what_either_supports(self) -> None:
        both = _supported(frozenset({"emscripten", "windows"}), ())
        self.assertEqual(both, _supported(frozenset({"emscripten"}), ()) | _supported(frozenset({"windows"}), ()))
        self.assertEqual(both, {"address", "leak", "undefined"})

    def test_the_answers_keep_the_auxiliary_code_named(self) -> None:
        # Only the named examples hold C++.
        build = PROJECT + "add_executable(app src/a.c)\n"
        files = {"CMakeLists.txt": build, "src/a.c": "int main(void) {}\n", "examples/e.cpp": "int main() {}\n"}
        with temp_project(files) as root:
            found = sanitizer_answers("C++", make_context(root, auxiliary=("examples/",)).facts)
        self.assertEqual(dict(found.auxiliary), {".": ("examples/",)})

    def test_threads_ask_for_thread_sanitizer_too(self) -> None:
        build = PROJECT + "find_package(Threads)\n" + self.WINDOWS.replace("WIN32", "APPLE")
        [mac] = self._code({"CMakeLists.txt": build, "src/win32.cpp": ""}, ["macos-latest"])
        self.assertEqual(mac.missing, {"thread"})

    def test_emscripten_code_is_reached_by_emscripten_builds_on_any_os(self) -> None:
        build = (
            PROJECT + "add_compile_options(-fsanitize=address)\nadd_executable(app src/main.cpp)\n"
            "if(EMSCRIPTEN)\n  target_sources(app PRIVATE src/web.cpp)\nendif()\n"
        )
        files = {"CMakeLists.txt": build, "src/web.cpp": ""}
        ci = github_job("macos-latest", "emcmake cmake -B build")
        [web] = platform_code("C++", ".", project_facts({"src/main.cpp": "", **files, **ci}))
        self.assertEqual(
            (web.platforms, web.supported, web.ran), ({"emscripten"}, {"address", "leak", "undefined"}, {"address"})
        )

    def test_how_it_is_named_and_reached(self) -> None:
        code = PlatformCode(
            platforms=frozenset({"windows"}),
            files=("a.cpp", "b.cpp"),
            supported=frozenset({"address"}),
            ran=frozenset(),
            missing=frozenset(),
        )
        self.assertEqual(
            (code.where, code.shown, code.reached), ("windows", "code only windows builds (a.cpp, b.cpp)", False)
        )
        several = replace(code, platforms=frozenset({"macos", "linux", "other"}), files=("c.cpp",))
        self.assertEqual(several.shown, "code only linux, macos and other platforms build (c.cpp)")
        self.assertEqual(
            replace(code, platforms=frozenset({"other"})).shown, "code only other platforms build (a.cpp, b.cpp)"
        )
        self.assertTrue(replace(code, ran=frozenset({"address", "thread"})).reached)
        self.assertFalse(replace(code, ran=frozenset({"thread"})).reached)
        self.assertTrue(replace(code, ran=frozenset({UNNAMED})).reached)

    def test_it_is_in_the_answer(self) -> None:
        code = PlatformCode(
            platforms=frozenset({"windows", "macos"}),
            files=("a.cpp",),
            supported=frozenset({"undefined", "address"}),
            ran=frozenset({"address"}),
            missing=frozenset({"undefined"}),
            unknown=True,
        )
        self.assertEqual(
            code.as_dict(),
            {
                "platforms": ["macos", "windows"],
                "files": ["a.cpp"],
                "supported": ["address", "undefined"],
                "ran": ["address"],
                "missing": ["undefined"],
                "unknown": True,
                "unrun": False,
                "share": 0.0,
            },
        )
        facts = project_facts({"CMakeLists.txt": PROJECT + self.WINDOWS, "src/main.cpp": "", "src/win32.cpp": ""})
        [answer] = sanitizer_answers("C++", facts).units
        self.assertEqual(answer.as_dict()["platform_code"], [found.as_dict() for found in answer.platform_code])
        self.assertEqual(len(answer.platform_code), 1)
        self.assertEqual(
            sanitizer_names(["undefined", "address", "leak"]),
            ["AddressSanitizer", "LeakSanitizer", "UndefinedBehaviorSanitizer"],
        )

    def test_meson_code_only_some_platforms_build(self) -> None:
        build = (
            "project('app', 'cpp', default_options: ['b_sanitize=address,undefined'])\n"
            "src = ['src/main.cpp']\nif host_machine.system() == 'windows'\n  src += 'src/win32.cpp'\nendif\n"
            "executable('app', src)\n"
        )
        for runners, status in ((["ubuntu-latest"], Status.FAIL), (["ubuntu-latest", "windows-latest"], Status.PASS)):
            with self.subTest(runners=runners):
                ci = github_job("${{ matrix.os }}", "meson setup build", matrix={"os": runners})
                files = {"meson.build": build, "src/win32.cpp": "", **ci}
                self.assertEqual(run_in_layout(self, "Meson C++", sanitizers, files).status, status)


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

    RUN = "google/clusterfuzzlite/actions/run_fuzzers@v1"

    TARGET: ClassVar[dict[str, str]] = {
        "fuzz/json.cpp": 'extern "C" int LLVMFuzzerTestOneInput(const char*, unsigned long) { return 0; }\n'
    }

    def _fuzzed(self, *sanitizers: str, build: str = "") -> Result:
        steps = [{"uses": self.RUN, "with": {"sanitizer": found}} for found in sanitizers]
        workflow = {"on": "pull_request", "jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": steps}}}
        ci = {".github/workflows/fuzz.yml": json.dumps(workflow), **self.TARGET}
        return _cmake(self, build, ci)

    def test_sanitizers_only_in_fuzzing_beside_a_job_not_read_is_unknown(self) -> None:
        """The job may run the tests under them (docs/rules.md section 1, rule 2)."""
        steps = [{"uses": self.RUN, "with": {"sanitizer": found}} for found in ("address", "undefined")]
        jobs = {
            "fuzz": {"runs-on": "ubuntu-latest", "steps": steps},
            "other": {"runs-on": "ubuntu-latest", "steps": [{"run": "${{ inputs.tests }}"}]},
        }
        ci = {".github/workflows/fuzz.yml": json.dumps({"on": "pull_request", "jobs": jobs}), **self.TARGET}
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
            {"uses": self.RUN, "with": {"sanitizer": "address"}},
            {"uses": cifuzz, "with": {"sanitizer": "undefined"}},
        ]
        workflow = {"on": "pull_request", "jobs": {"fuzz": {"runs-on": "ubuntu-latest", "steps": steps}}}
        result = _cmake(self, "", {".github/workflows/fuzz.yml": json.dumps(workflow), **self.TARGET})
        runners = "ClusterFuzzLite fuzz targets and CIFuzz fuzz targets"
        self.assertEqual(result.message, f"sanitizers run only in the {runners}: only what they reach is checked")

    def test_fuzz_targets_reach_only_their_own_language(self) -> None:
        workflow = {
            "on": "pull_request",
            "jobs": {
                "fuzz": {"runs-on": "ubuntu-latest", "steps": [{"uses": self.RUN, "with": {"sanitizer": "address"}}]}
            },
        }
        files = {
            "CMakeLists.txt": "project(p LANGUAGES C CXX)\nadd_executable(m main.c)\nadd_library(l lib.cpp)\n",
            "lib.cpp": "int one() { return 1; }\n",
            "main.c": "int main(void) { return 0; }\n",
            **self.TARGET,
        }
        files[".github/workflows/fuzz.yml"] = json.dumps(workflow)
        with temp_project(files) as root:
            result = sanitizers.run(make_context(root))
        statuses = {place.ecosystem: place.result.status for place in result.places}
        self.assertEqual((statuses.get("C"), statuses.get("C++")), (Status.FAIL, Status.WARN))

    def test_a_runner_given_no_sanitizer_uses_address(self) -> None:
        result = _cmake(self, "", {**workflow_steps({"uses": self.RUN.partition("@")[0]}), **self.TARGET})
        self.assertEqual(result.message, "missing sanitizers: UndefinedBehaviorSanitizer")

    def test_a_runner_with_no_fuzz_target_checks_nothing(self) -> None:
        self.assertEqual(_cmake(self, "", workflow_steps({"uses": self.RUN})).status, Status.FAIL)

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
