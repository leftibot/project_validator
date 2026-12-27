from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.ci_build_types import ci_build_types
from project_validator.ci import CiAnalysis
from project_validator.ci.defunct import Defunct
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts
from project_validator.project_map import map_project
from tests.support import (
    BARE_PROJECT,
    GITHUB_WORKFLOW,
    WELL_CONFIGURED,
    WELL_CONFIGURED_RUST,
    github_job,
    layouts_checked_as,
    make_context,
    run_as,
    run_in_every_layout,
    temp_project,
)


def _workflow(matrix: Mapping[str, object], configure: str, *before: Mapping[str, object]) -> dict[str, str]:
    steps = [*before, {"run": configure}]
    job = {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": matrix}, "steps": steps}
    return {".github/workflows/ci.yml": json.dumps({"jobs": {"build": job}})}


def each_combination(noun: str) -> str:
    """The hint a failure gives."""
    return f"build Debug and Release on each OS and {noun} CI runs on"


# cmake_template's options: on by default where the compiler supports them, off in packaging maintainer mode;
# Clang and GCC on Windows have no ASan.
_OPTIONS = """cmake_minimum_required(VERSION 3.21)
project(p CXX)
if(myproject_PACKAGING_MAINTAINER_MODE)
  option(myproject_ENABLE_SANITIZER_ADDRESS "" OFF)
elseif(WIN32 AND NOT MSVC)
  option(myproject_ENABLE_SANITIZER_ADDRESS "" OFF)
else()
  option(myproject_ENABLE_SANITIZER_ADDRESS "" ON)
endif()
add_executable(app main.cpp)
"""
_PREFIX = "-D${{ env.PROJECT_NAME }}"
# A CI file read only heuristically, whose note every result keeps.
_HEURISTIC = {"Jenkinsfile": "// builds nothing\n"}
_HEURISTIC_NOTE = "Jenkinsfile: Jenkins is scanned heuristically"
_CONFIGURE = "cmake -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}"
# cmake_template sets PROJECT_NAME from a file at run time, so CI leaves the prefix unresolved.
_EXPORT = {"uses": "cardinalby/export-env-action@v2", "with": {"envFile": ".github/constants.env"}}
_MAINTAINER = (
    "cmake -DCMAKE_CXX_COMPILER=${{ matrix.compiler }} -DCMAKE_BUILD_TYPE:STRING=${{matrix.build_type}}"
    " -D${{ env.PROJECT_NAME }}_PACKAGING_MAINTAINER_MODE:BOOL=${{matrix.maintainer}}"
)


class CiBuildTypesTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, ci_build_types, files)

    # Only compiled languages have build types.
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertLessEqual(C_FAMILY | {"Rust"}, ci_build_types.languages)
        self.assertNotIn("Python", ci_build_types.languages)

    def test_fails_without_ci(self) -> None:
        self.assertEqual(
            self._run(BARE_PROJECT),
            Result.failed("no CI configuration found", "add a CI configuration that builds Debug and Release"),
        )

    def test_fails_without_a_known_platform(self) -> None:
        result = self._run({".github/workflows/ci.yml": "jobs: {}\n", **_HEURISTIC})
        self.assertEqual(result.message, "no OS/compiler combination found in what CI runs")
        self.assertEqual(
            (result.details, result.notes),
            (
                (
                    "name the OS and the compiler of each CI job, and build Debug and Release on each OS and compiler "
                    "CI runs on",
                ),
                (_HEURISTIC_NOTE,),
            ),
        )

    def test_notes_on_ci_read_heuristically_stay_with_every_result(self) -> None:
        both = {"os": ["ubuntu-latest"], "build_type": ["Debug", "Release"]}
        for matrix, status in ((both, Status.PASS), ({"os": ["ubuntu-latest"], "build_type": ["Debug"]}, Status.FAIL)):
            with self.subTest(status=status):
                result = self._run({**_workflow(matrix, _CONFIGURE), **_HEURISTIC})
                self.assertEqual(result.status, status)
                self.assertEqual(result.notes, (_HEURISTIC_NOTE,))

    def test_names_each_combination_that_could_run_a_sanitizer_ci_runs_elsewhere(self) -> None:
        matrix = {
            "os": ["ubuntu-latest", "windows-latest"],
            "build_type": ["Debug", "Release"],
            "compiler": ["clang"],
        }
        flags = "${{ matrix.os == 'ubuntu-latest' && '-fsanitize=address,undefined' || '' }}"
        configure = f'{_CONFIGURE} -DCMAKE_CXX_COMPILER=${{{{ matrix.compiler }}}} -DCMAKE_CXX_FLAGS="{flags}"'
        result = run_as(self, ci_build_types, _workflow(matrix, configure), CXX)
        self.assertEqual(
            result,
            Result.passed(
                "all 2 OS/compiler combinations build Debug and Release; ASan and UBSan each run in Debug and "
                "Release builds",
            ).noted("windows / clang could also build with ASan, UBSan, as CI does elsewhere"),
        )

    def test_passes_with_debug_and_release_everywhere_and_sanitizers_in_both(self) -> None:
        result = self._run(WELL_CONFIGURED)
        self.assertEqual(result.status, Status.PASS, result.details)
        self.assertEqual(
            result.message,
            "all 5 OS/compiler combinations build Debug and Release; sanitizers run in Debug and Release builds",
        )

    def test_fails_when_build_type_is_never_specified(self) -> None:
        result = self._run(_workflow({"os": ["ubuntu-latest"]}, "cmake -S . -B build"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "1 OS/compiler combination does not build Debug and Release")
        self.assertIn("linux / gcc: no build type specified", result.details)

    def test_a_preset_not_read_leaves_the_build_type_unknown(self) -> None:
        """OpenStudio's `cmake --preset conan-release`, a preset Conan writes (#767): it may set the build type."""
        files = _workflow({"os": ["ubuntu-latest"]}, "cmake --preset conan-release")
        result = self._run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        unread = "not read: the build type preset conan-release sets (`cmake --preset conan-release`)"
        self.assertIn(unread, result.details)
        allowed = run_in_every_layout(self, ci_build_types, files, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.FAIL)
        self.assertIn("linux / gcc: no build type specified", allowed.details)

    def test_a_checked_in_preset_s_build_type_is_read(self) -> None:
        """A preset in the project's CMakePresets.json is read: its build type is known (#767)."""
        presets = (
            '{"version": 3, "configurePresets": ['
            '{"name": "debug", "binaryDir": "b/d", "cacheVariables": {"CMAKE_BUILD_TYPE": "Debug"}},'
            '{"name": "release", "binaryDir": "b/r", "cacheVariables": {"CMAKE_BUILD_TYPE": "Release"}}]}'
        )
        matrix = {"os": ["ubuntu-latest"], "preset": ["debug", "release"]}
        files = {**_workflow(matrix, "cmake --preset ${{ matrix.preset }}"), "CMakePresets.json": presets}
        result = self._run(files)
        self.assertEqual(result.status, Status.PASS, result)
        # Read, it sets no build type: none is built, which is known. So too with no cache variables, or only inherited.
        for bare in (
            '{"version": 3, "configurePresets": [{"name": "ci", "cacheVariables": {"X": "1"}}]}',
            '{"version": 3, "configurePresets": [{"name": "ci", "generator": "Ninja", "binaryDir": "b"}]}',
            '{"version": 3, "configurePresets": [{"name": "base", "hidden": true}, '
            '{"name": "ci", "inherits": "base"}]}',
        ):
            files = {**_workflow({"os": ["ubuntu-latest"]}, "cmake --preset ci"), "CMakePresets.json": bare}
            with self.subTest(presets=bare):
                read = self._run(files)
                self.assertEqual(read.status, Status.FAIL, read)
                self.assertIn("linux / gcc: no build type specified", read.details)

    def test_a_build_type_given_beside_a_preset_is_known(self) -> None:
        matrix = {"os": ["ubuntu-latest"], "build_type": ["Debug", "Release"]}
        files = _workflow(matrix, "cmake --preset=ci -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}")
        self.assertEqual(self._run(files).status, Status.PASS)

    def test_counts_the_combinations_that_do_not_build_both(self) -> None:
        matrix = {"os": ["ubuntu-latest", "macos-latest", "windows-latest"]}
        types = "${{ matrix.os == 'ubuntu-latest' && '-DCMAKE_BUILD_TYPE=Debug' || '' }}"
        one_type = _workflow(matrix, f"cmake -S . -B build {types}")
        self.assertEqual(self._run(one_type).message, "3 of 3 OS/compiler combinations do not build Debug and Release")
        both = {
            "runs-on": "ubuntu-latest",
            "strategy": {"matrix": {"build_type": ["Debug", "Release"]}},
            "steps": [{"run": "cmake -S . -B build -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}"}],
        }
        result = self._run({**one_type, ".github/workflows/both.yml": json.dumps({"jobs": {"both": both}})})
        self.assertEqual(result.message, "2 of 3 OS/compiler combinations do not build Debug and Release")

    def test_fails_when_only_one_kind_is_built(self) -> None:
        matrix = {"os": ["ubuntu-latest"], "sanitize": ["ON", "OFF"]}
        result = self._run(
            _workflow(matrix, "cmake -DCMAKE_BUILD_TYPE=Release -DENABLE_SANITIZERS=${{ matrix.sanitize }}")
        )
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.details, ("linux / gcc: missing Debug", each_combination("compiler")))

    def test_no_sanitizer_is_left_to_the_sanitizers_check(self) -> None:
        matrix = {"os": ["ubuntu-latest"], "build_type": ["Debug", "Release"]}
        result = self._run(_workflow(matrix, "cmake -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}"))
        self.assertEqual(result, Result.passed("1 OS/compiler combination builds Debug and Release"))

    def test_warns_when_a_sanitizer_runs_in_one_build_type_only(self) -> None:
        matrix = {
            "os": ["ubuntu-latest"],
            "build_type": ["Debug", "Release"],
            "flags": ["-fsanitize=address,undefined", "-fsanitize=undefined"],
            "exclude": [{"build_type": "Release", "flags": "-fsanitize=address,undefined"}],
        }
        configure = 'cmake -DCMAKE_BUILD_TYPE=${{ matrix.build_type }} -DCMAKE_CXX_FLAGS="${{ matrix.flags }}"'
        result = self._run(_workflow(matrix, configure))
        self.assertEqual(
            result,
            Result.warned(
                "1 OS/compiler combination builds Debug and Release, but ASan runs only in Debug builds",
                "run each sanitizer in a Debug and in a Release build: optimization changes which bugs it can see",
                cause="core-only",
            ),
        )

    def test_warns_naming_each_one_sided_sanitizer_and_keeps_the_notes(self) -> None:
        matrix = {"os": ["ubuntu-latest"], "build_type": ["Debug", "Release"]}
        flags = "${{ matrix.build_type == 'Debug' && '-fsanitize=address,undefined' || '' }}"
        result = self._run({**_workflow(matrix, f'{_CONFIGURE} -DCMAKE_CXX_FLAGS="{flags}"'), **_HEURISTIC})
        self.assertEqual(
            result.message,
            "1 OS/compiler combination builds Debug and Release, but ASan runs only in Debug builds; UBSan runs "
            "only in Debug builds",
        )
        self.assertEqual(result.notes, (_HEURISTIC_NOTE,))

    def test_every_combination_needs_both_build_types(self) -> None:
        matrix = {
            "os": ["ubuntu-latest"],
            "compiler": ["gcc", "clang"],
            "build_type": ["Debug", "Release"],
            "exclude": [{"compiler": "clang", "build_type": "Debug"}],
        }
        configure = "cmake -DCMAKE_CXX_COMPILER=${{ matrix.compiler }} -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}"
        result = self._run(_workflow(matrix, configure))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("1 of 2 OS/compiler combinations", result.message)
        self.assertEqual(result.details, ("linux / clang: missing Debug", each_combination("compiler")))

    def test_sanitizers_come_from_the_build_files_options_where_ci_builds(self) -> None:
        """cmake_template: ASan is on unless maintainer mode, and never with Clang on Windows, whose job gets a note
        that its compiler could run it."""
        matrix = {
            "os": ["ubuntu-latest", "windows-latest"],
            "compiler": ["clang"],
            "build_type": ["Release", "Debug"],
            "maintainer": ["ON", "OFF"],
        }
        files = {**_workflow(matrix, _MAINTAINER, _EXPORT), "CMakeLists.txt": _OPTIONS, "main.cpp": "int main() {}\n"}
        result = run_as(self, ci_build_types, files, CXX)
        self.assertEqual(
            result,
            Result.passed(
                "all 2 OS/compiler combinations build Debug and Release; ASan runs in Debug and Release builds",
            ).noted("windows / clang could also build with ASan, as CI does elsewhere"),
        )

    def test_the_project_map_shows_each_job_s_sanitizers_as_judged(self) -> None:
        matrix = {"os": ["ubuntu-latest"], "compiler": ["clang"], "build_type": ["Debug"], "maintainer": ["OFF"]}
        files = {**_workflow(matrix, _MAINTAINER, _EXPORT), "CMakeLists.txt": _OPTIONS, "main.cpp": "int main() {}\n"}
        with temp_project(files) as root:
            jobs = make_context(root).structure.ci_jobs
        self.assertEqual([sorted(map(str, job.configurations)) for job in jobs], [["Debug + ASan"]])

    def test_the_project_map_names_each_defunct_configuration_s_files(self) -> None:
        defunct = Defunct(provider="Travis CI", paths=(".travis.yml", "ci/travis.sh"))
        found = map_project(Facts(), (), CiAnalysis(jobs=(), notes=()), (defunct,))
        self.assertEqual(found.ci_defunct, ("Travis CI (.travis.yml, ci/travis.sh)",))

    def test_the_compiler_decides_an_option_s_default(self) -> None:
        """MSVC on Windows builds with ASan; Clang there does not."""
        matrix = {
            "os": ["windows-latest"],
            "compiler": ["msvc", "clang"],
            "build_type": ["Release", "Debug"],
            "maintainer": ["OFF"],
        }
        files = {**_workflow(matrix, _MAINTAINER, _EXPORT), "CMakeLists.txt": _OPTIONS, "main.cpp": "int main() {}\n"}
        result = run_as(self, ci_build_types, files, CXX)
        self.assertEqual(result.notes, ("windows / clang could also build with ASan, as CI does elsewhere",))

    def test_each_job_is_configured_by_its_own_definitions(self) -> None:
        jobs = {
            name: {
                "runs-on": runner,
                "strategy": {"matrix": {"build_type": ["Debug", "Release"]}},
                "steps": [
                    _EXPORT,
                    {"run": f"{_CONFIGURE} {_PREFIX}_PACKAGING_MAINTAINER_MODE={mode}"},
                ],
            }
            for name, runner, mode in (("packaged", "ubuntu-latest", "ON"), ("checked", "macos-latest", "OFF"))
        }
        files = {
            ".github/workflows/ci.yml": json.dumps({"jobs": jobs}),
            "CMakeLists.txt": _OPTIONS,
            "main.cpp": "int main() {}\n",
        }
        result = run_as(self, ci_build_types, files, CXX)
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("linux / gcc could also build with ASan, as CI does elsewhere", result.notes)

    def test_an_option_on_in_debug_builds_only_warns(self) -> None:
        options = (
            "cmake_minimum_required(VERSION 3.21)\nproject(p CXX)\n"
            'if(CMAKE_BUILD_TYPE STREQUAL "Debug")\n  option(p_ENABLE_SANITIZER_ADDRESS "" ON)\n'
            'else()\n  option(p_ENABLE_SANITIZER_ADDRESS "" OFF)\nendif()\nadd_executable(app main.cpp)\n'
        )
        matrix = {"os": ["ubuntu-latest"], "build_type": ["Release", "Debug"]}
        files = {
            **_workflow(matrix, "cmake -DCMAKE_BUILD_TYPE=${{ matrix.build_type }}"),
            "CMakeLists.txt": options,
            "main.cpp": "int main() {}\n",
        }
        result = run_as(self, ci_build_types, files, CXX)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("ASan runs only in Debug builds", result.message)

    def test_a_prefix_ci_leaves_unresolved_matches_the_one_option_it_can_be(self) -> None:
        """Maintainer mode on everywhere: no sanitizer, read through the `${{ env.PROJECT_NAME }}` prefix."""
        matrix = {
            "os": ["ubuntu-latest"],
            "compiler": ["gcc"],
            "build_type": ["Release", "Debug"],
            "maintainer": ["ON"],
        }
        files = {**_workflow(matrix, _MAINTAINER, _EXPORT), "CMakeLists.txt": _OPTIONS, "main.cpp": "int main() {}\n"}
        result = run_as(self, ci_build_types, files, CXX)
        self.assertEqual(result, Result.passed("1 OS/compiler combination builds Debug and Release"))


class RustCiBuildTypesTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, ci_build_types, files, RUST)

    def test_passes_with_debug_and_release_everywhere_and_sanitizers_in_both(self) -> None:
        result = self._run(dict(WELL_CONFIGURED_RUST))
        self.assertEqual(
            result,
            Result.passed(
                "all 6 OS/Rust toolchain combinations build Debug and Release; ASan runs in Debug and Release builds"
            ),
        )

    def test_fails_without_a_known_platform(self) -> None:
        result = self._run({GITHUB_WORKFLOW: "jobs: {}\n"})
        self.assertEqual(result.message, "no OS/Rust toolchain combination found in what CI runs")

    def test_a_build_type_missing_beside_a_command_not_read_is_unknown(self) -> None:
        """The command not read may build it (docs/rules.md section 1, rule 2)."""
        files = github_job("ubuntu-latest", "cargo +stable build --release && ${{ inputs.debug_build }}")
        result = self._run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(result.message.startswith("which build types CI builds is unknown"))
        allowed = run_as(self, ci_build_types, files, RUST, options=Options(allow_unknown=True))
        self.assertEqual(allowed.status, Status.FAIL)

    def test_a_build_type_missing_beside_a_job_or_matrix_not_read_is_unknown(self) -> None:
        """Either may build it (docs/rules.md section 1, rule 2)."""
        build = {"runs-on": "ubuntu-latest", "steps": [{"run": "cargo +stable build --release"}]}
        matrix = {"runs-on": "${{ matrix.os }}", "strategy": {"matrix": "${{ fromJSON(needs.p.outputs.m) }}"}}
        for name, job in (("job", {"uses": "org/repo/.github/workflows/x.yml@v1"}), ("matrix", {**build, **matrix})):
            files = {GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": {"a": build, "b": job}})}
            with self.subTest(name):
                self.assertEqual(self._run(files).status, Status.UNKNOWN)

    def test_fails_when_only_release_is_built_without_sanitizers(self) -> None:
        release_only = "cargo +stable build --release && cargo +stable test --release"
        result = self._run(github_job("ubuntu-latest", release_only))
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.details,
            (
                "linux / stable: missing Debug",
                each_combination("Rust toolchain"),
            ),
        )

    def test_fails_when_no_cargo_command_builds(self) -> None:
        result = self._run(github_job("ubuntu-latest", "cargo clippy", "cargo test --profile ci"))
        self.assertEqual(
            result.details, ("linux / default: no build type specified", each_combination("Rust toolchain"))
        )

    def test_python_is_not_judged(self) -> None:
        self.assertEqual(layouts_checked_as(ci_build_types, PYTHON), ())
