from __future__ import annotations

import unittest

from project_validator.c_family.extensions import _practice
from project_validator.checks.compiler_extensions import compiler_extensions
from project_validator.core import Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.facts import Facts
from project_validator.facts.practices import Evidence, Practice, PracticeName, Wording
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    OUTSIDE_TRIGGER,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    build_setting,
    c_family_layouts_built_with,
    ci_running,
    github_job,
    layout_project,
    make_context,
    project_facts,
    run_in_layout,
    temp_project,
)

# The check runs alone here, so the hint is the policy's wording, not yet fitted to the project.
CXX_HINT = (
    "compile with -std=c++20, not its GNU dialect (CMake: set(CMAKE_CXX_EXTENSIONS OFF); Meson: default_options: "
    "['cpp_std=c++20'])"
)
C_HINT = (
    "compile with -std=c17, not its GNU dialect (CMake: set(CMAKE_C_EXTENSIONS OFF); Meson: default_options: "
    "['c_std=c17'])"
)
CXX_FAILED = Result.failed("C++ compiler extensions are never disabled", CXX_HINT)
C_FAILED = Result.failed("C compiler extensions are never disabled", C_HINT)


def _cxx(files: dict[str, str], test: unittest.TestCase) -> Result:
    """The result in a CMake C++ project."""
    return run_in_layout(test, "CMake C++", compiler_extensions, files)


class CxxExtensionsTests(unittest.TestCase):
    # C, C++ and Fortran have compiler extensions (Fortran's dialects).
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertEqual(compiler_extensions.languages, C_FAMILY | {"Fortran"})

    def test_fails_when_extensions_are_never_disabled(self) -> None:
        self.assertEqual(_cxx(BARE_PROJECT, self), CXX_FAILED)

    def test_passes_when_disabled_globally(self) -> None:
        for layout in c_family_layouts_built_with(compiler_extensions, "CMake"):
            with layout_project(self, layout, WELL_CONFIGURED) as root:
                self.assertEqual(compiler_extensions.run(make_context(root)).status, Status.PASS)
        expected = Result.passed("C++ compiler extensions are disabled with set(CMAKE_CXX_EXTENSIONS OFF)")
        self.assertEqual(_cxx(WELL_CONFIGURED, self), expected)

    def test_passes_when_disabled_on_the_cmake_command_line(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                configure = ci_running(provider, "cmake -S . -B build -DCMAKE_CXX_EXTENSIONS:BOOL=OFF")
                result = _cxx({"CMakeLists.txt": "project(p LANGUAGES CXX)\n", **configure}, self)
                if provider in UNSTRUCTURED_CI_FILES:
                    self.assertIn(result.status, (Status.PASS, Status.UNKNOWN))
                elif provider in OUTSIDE_TRIGGER:
                    self.assertEqual(result.status, Status.UNKNOWN, result)
                else:
                    expected = "C++ compiler extensions are disabled with -DCMAKE_CXX_EXTENSIONS=OFF"
                    self.assertEqual(result, Result.passed(expected))

    def test_passes_when_disabled_in_a_cmake_preset(self) -> None:
        preset = '{"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_CXX_EXTENSIONS": false}}]}'
        result = _cxx({"CMakeLists.txt": "project(p LANGUAGES CXX)\n", "CMakePresets.json": preset}, self)
        self.assertEqual(
            result.message, "C++ compiler extensions are disabled with CMAKE_CXX_EXTENSIONS OFF in a preset"
        )

    def test_a_c_preset_passes_with_no_advice_as_a_cxx_one_does(self) -> None:
        """C's preset counts as C++'s does: the advice is only for a target's own setting (#838)."""
        preset = '{"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_C_EXTENSIONS": false}}]}'
        files = {"CMakeLists.txt": "project(p LANGUAGES C)\n", "CMakePresets.json": preset}
        result = run_in_layout(self, "CMake C", compiler_extensions, files)
        self.assertEqual(
            result, Result.passed("C compiler extensions are disabled with CMAKE_C_EXTENSIONS OFF in a preset")
        )

    def test_per_target_property_passes_and_suggests_the_global_setting(self) -> None:
        build = "project(p LANGUAGES CXX)\nset_target_properties(lib PROPERTIES CXX_STANDARD 20 CXX_EXTENSIONS OFF)\n"
        result = _cxx({"CMakeLists.txt": build}, self)
        self.assertEqual(
            result, Result.passed("C++ compiler extensions are disabled with CXX_EXTENSIONS OFF", CXX_PREFERENCE)
        )

    def test_set_property_on_a_target_counts(self) -> None:
        result = _cxx({"CMakeLists.txt": "set_property(TARGET app PROPERTY CXX_EXTENSIONS FALSE)\n"}, self)
        self.assertEqual(result.status, Status.PASS)

    def test_extensions_turned_on_or_commented_out_do_not_count(self) -> None:
        build = "set(CMAKE_CXX_EXTENSIONS ON)\n# set(CMAKE_CXX_EXTENSIONS OFF)\n"
        self.assertEqual(_cxx({"CMakeLists.txt": build}, self), CXX_FAILED)

    def test_disabling_only_c_extensions_does_not_cover_cxx(self) -> None:
        build = "project(p LANGUAGES C CXX)\nset(CMAKE_C_EXTENSIONS OFF)\n"
        self.assertEqual(_cxx({"CMakeLists.txt": build}, self), CXX_FAILED)

    def test_c_is_judged_by_its_own_setting(self) -> None:
        passed = run_in_layout(
            self, "CMake C", compiler_extensions, {"CMakeLists.txt": "set(CMAKE_C_EXTENSIONS OFF)\n"}
        )
        self.assertEqual(passed, Result.passed("C compiler extensions are disabled with set(CMAKE_C_EXTENSIONS OFF)"))
        self.assertEqual(
            run_in_layout(self, "CMake C", compiler_extensions, {"CMakeLists.txt": "project(p C)\n"}), C_FAILED
        )


CXX_PREFERENCE = "consider set(CMAKE_CXX_EXTENSIONS OFF) so that every target has extensions disabled"


class MesonCxxExtensionsTests(unittest.TestCase):
    def _run(self, meson: str, files: dict[str, str] | None = None, source: str = "src/main.cpp") -> Result:
        with temp_project({"meson.build": meson, source: "", **(files or {})}) as root:
            return compiler_extensions.run(make_context(root))

    def test_fails_when_the_standard_is_never_set(self) -> None:
        for layout in c_family_layouts_built_with(compiler_extensions, "Meson"):
            with layout_project(self, layout) as root:
                result = compiler_extensions.run(make_context(root))
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("never disabled", result.message)

    def test_passes_with_a_standard_cpp_std(self) -> None:
        result = self._run("project('app', 'cpp', default_options: ['cpp_std=c++20'])\n")
        self.assertEqual(result, Result.passed("C++ compiler extensions are disabled with cpp_std=c++20"))

    def test_passes_with_cpp_std_set_in_ci(self) -> None:
        ci = github_job("ubuntu-latest", "meson setup b -Dcpp_std=c++23")
        self.assertEqual(self._run("project('app', 'cpp')\n", ci).status, Status.PASS)

    def test_gnu_or_vc_standards_do_not_count(self) -> None:
        for std in ("gnu++20", "vc++latest"):
            with self.subTest(std=std):
                self.assertEqual(self._run(f"project('app', 'cpp', default_options: ['cpp_std={std}'])\n"), CXX_FAILED)

    def test_c_projects_need_a_standard_c_std(self) -> None:
        def run(meson: str) -> Result:
            return self._run(meson, source="src/main.c")

        self.assertEqual(run("project('app', 'c', default_options: ['c_std=c17'])\n").status, Status.PASS)
        self.assertEqual(run("project('app', 'c', default_options: ['c_std=gnu17'])\n"), C_FAILED)
        self.assertEqual(run("project('app', 'c')\n"), C_FAILED)

    def test_objective_c_takes_c_std_and_objective_cpp_takes_cpp_std(self) -> None:
        """Meson has no objc_std or objcpp_std: Objective-C uses c_std, Objective-C++ cpp_std (its objc.py)."""
        for language, source, std in (("objc", "src/main.m", "c_std=c17"), ("objcpp", "src/main.mm", "cpp_std=c++20")):
            with self.subTest(language=language):
                meson = f"project('app', 'c', 'cpp', '{language}', default_options: ['{std}'])\n"
                result = self._run(meson, {"src/lib.c": "", "src/lib.cpp": ""}, source=source)
                self.assertIn(
                    f"Objective-{'C++' if language == 'objcpp' else 'C'} compiler extensions are disabled with {std}",
                    result.message,
                )

    def test_cmake_settings_count_wherever_they_are_set(self) -> None:
        preset = '{"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_CXX_EXTENSIONS": false}}]}'
        self.assertEqual(self._run("project('app', 'cpp')\n", {"CMakePresets.json": preset}).status, Status.PASS)


_OPTION = frozenset({"ENABLE_STRICT"})
# Each whole-build setting false (outside a preset, in one), a target's own, and Meson's standard.
_SETTINGS = (
    build_setting("CMAKE_C_EXTENSIONS", "OFF", requires=_OPTION),
    build_setting("CMAKE_C_EXTENSIONS", "ON", path="sub/CMakeLists.txt"),
    build_setting("CMAKE_C_EXTENSIONS", "OFF", path="CMakePresets.json"),
    build_setting("C_EXTENSIONS", "OFF", target="app"),
    build_setting("C_EXTENSIONS", "OFF", path="whole/CMakeLists.txt"),  # not a target's own
    build_setting("C_EXTENSIONS", "ON", path="lib/CMakeLists.txt", target="lib"),
    build_setting("c_std", "c17", build_system="Meson", path="meson.build"),
    build_setting("c_std", "gnu17", build_system="Meson", path="meson.build"),
    build_setting("c_std", "c11", build_system="Meson", path="sub/meson.build", target="lib"),
    build_setting("c_std", "c17", path="cmake/CMakeLists.txt"),  # CMake's, not Meson's
    build_setting("OTHER_EXTENSIONS", "OFF", path="other/CMakeLists.txt", target="other"),
)


class PracticeBuiltTests(unittest.TestCase):
    """`_practice` runs when its module loads, before any test: built here, it gives C's practice."""

    @staticmethod
    def _built() -> Practice:
        return _practice("C", "C", "c_std", r"c\d\w*", "c17")

    def test_its_name_languages_and_wording(self) -> None:
        built, global_setting = self._built(), "set(CMAKE_C_EXTENSIONS OFF)"
        self.assertEqual(
            (built.name, built.languages, built.any_one, built.reads),
            (PracticeName.EXTENSIONS, frozenset({"C"}), True, ("CMake", "Meson")),
        )
        self.assertEqual(
            built.words,
            Wording(
                kind="C standard settings",
                hint=C_HINT,
                passed="C compiler extensions are disabled with {found}",
                failed="C compiler extensions are never disabled",
                question="whether C compiler extensions are disabled",
                preferred=(
                    global_setting,
                    "-DCMAKE_C_EXTENSIONS=OFF",
                    "CMAKE_C_EXTENSIONS OFF in a preset",
                    "c_std=c17",
                ),
                preference=f"consider {global_setting} so that every target has extensions disabled",
            ),
        )

    def test_its_requirements(self) -> None:
        requirements = self._built().requirements(project_facts({}), None)
        names = [requirement.name for requirement in requirements]
        self.assertEqual(
            names,
            [
                "set(CMAKE_C_EXTENSIONS OFF)",
                "-DCMAKE_C_EXTENSIONS=OFF",
                "CMAKE_C_EXTENSIONS OFF in a preset",
                "C_EXTENSIONS OFF",
                "c_std=c17",
            ],
        )
        meson = requirements[-1].runs
        self.assertEqual(
            [bool(meson and meson.search(line)) for line in ("-Dc_std=c11", "-Dc_std=gnu11")], [True, False]
        )

    def test_what_each_requirement_finds(self) -> None:
        """Each whole-build setting false (outside a preset, in one), a target's own, and Meson's standard."""
        facts = Facts(_SETTINGS)
        requirements = self._built().requirements(facts, None)
        found = [list(requirement.found(facts, None)) for requirement in requirements]
        self.assertEqual(
            found,
            [
                [Evidence("CMakeLists.txt", _OPTION)],
                [],  # only on the command line
                [Evidence("CMakePresets.json")],
                [Evidence("CMakeLists.txt")],
                [Evidence("meson.build", frozenset(), "c_std=c17")],
            ],
        )
        cmake = requirements[1].runs
        lines = ("-DCMAKE_C_EXTENSIONS=OFF", "-DCMAKE_C_EXTENSIONS:BOOL=no", "-DCMAKE_C_EXTENSIONS=ON")
        self.assertEqual([bool(cmake and cmake.search(line)) for line in lines], [True, True, False])

    def test_it_is_skipped_without_c_sources(self) -> None:
        built = self._built()
        self.assertEqual(built.skipped(project_facts({"src/a.cpp": "int main() {}\n"})), "no C sources are compiled")
        self.assertIsNone(built.skipped(project_facts({"src/a.c": "int main(void) { return 0; }\n"})))
