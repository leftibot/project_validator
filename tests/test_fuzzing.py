"""The fuzz aspect: fuzz targets and property tests as kinds of test file, and the fuzzers defined by them."""

from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace

from project_validator.c_family.fuzzing import (
    AFL,
    C_FUZZ_TARGETS,
    C_PROPERTY_TESTS,
    LIBFUZZER,
)
from project_validator.core import Result, Status
from project_validator.ecosystems.dotnet.fuzzing import DOTNET_FUZZ_TARGETS, DOTNET_PROPERTY_TESTS, SHARPFUZZ
from project_validator.ecosystems.go import GO_FUZZ, GO_FUZZ_TARGETS, GO_PROPERTY_TESTS, GO_TEST_FILES
from project_validator.ecosystems.javascript.fuzzing import (
    JAZZER_JS,
    JS_FUZZ_TARGETS,
    JS_PROPERTY_TESTS,
)
from project_validator.ecosystems.jvm.fuzzing import JAZZER, JVM_FUZZ_TARGETS, JVM_PROPERTY_TESTS
from project_validator.ecosystems.python.fuzzing import ATHERIS, PYTHON_FUZZ_TARGETS, PYTHON_PROPERTY_TESTS
from project_validator.ecosystems.rust.fuzzing import (
    CARGO_FUZZ,
    RUST_FUZZ_TARGETS,
    RUST_PROPERTY_TESTS,
)
from project_validator.ecosystems.swift import SWIFT_FUZZ_TARGETS, SWIFT_LIBFUZZER, SWIFT_PROPERTY_TESTS
from project_validator.facts import Facts, Origin, Setting
from project_validator.facts.fuzzing import (
    FUZZ,
    RUNS,
    FuzzTargets,
    PropertyTests,
    fuzz_kinds,
    fuzzed,
    fuzzer,
    known_fuzz_targets,
    known_property_tests,
    property_kinds,
)
from project_validator.facts.roles import role
from project_validator.facts.testing import TestFile, TestFiles
from project_validator.facts.tools import ToolRun
from project_validator.policy.fuzzing import KEEP, judge_fuzzing
from project_validator.questions import Answer
from project_validator.questions.fuzz_corpus import NOT_SET, fuzz_time
from project_validator.questions.fuzzing import FuzzAnswer, _other, fuzzing
from project_validator.questions.tooling import Ran, ToolAnswer
from tests.support import (
    GITHUB_WORKFLOW,
    command,
    fixture_files,
    github_job,
    project_facts,
    workflow_steps,
)


def _run_names(facts: Facts, unit: str, language: str) -> tuple[str, ...]:
    """The names of the fuzzer runs that are not tools."""
    return tuple(run.name for run in _other(facts, unit, language))


class FuzzAspectTests(unittest.TestCase):
    def test_fuzz_targets_and_property_tests_are_test_files(self) -> None:
        for kind_type in (FuzzTargets, PropertyTests):
            kind = kind_type(name="k", languages=frozenset({"Python"}), path=re.compile(r"\.py$"))
            self.assertIsInstance(kind, TestFiles)

    def test_the_known_kind_names_are_those_of_the_known_kinds(self) -> None:
        self.assertIsInstance(known_fuzz_targets(), tuple)
        self.assertIsInstance(known_property_tests(), tuple)
        self.assertEqual(fuzz_kinds(), frozenset(kind.name for kind in known_fuzz_targets()))
        self.assertEqual(property_kinds(), frozenset(kind.name for kind in known_property_tests()))

    def test_a_fuzzer_is_defined_by_the_fuzz_target_files_of_its_targets(self) -> None:
        kind = FuzzTargets(
            name="python fuzz targets", languages=frozenset({"Python"}), path=re.compile(r"fuzz_.*\.py$")
        )
        tool = fuzzer(name="f", languages=frozenset({"Python"}), how="f", runs=lambda c, f: None, targets=(kind,))
        facts = Facts(
            [
                TestFile(origin=Origin(path="tests/fuzz/fuzz_x.py"), language="Python", kind="python fuzz targets"),
                TestFile(origin=Origin(path="tests/fuzz/fuzz_x.py"), language="Python", kind="python fuzz targets"),
                TestFile(
                    origin=Origin(path="tests/test_x.py"),
                    language="Python",
                    kind="test_*.py, *_test.py or tests/*_tests.py files",
                ),
            ]
        )
        self.assertEqual(tool.defined(FUZZ, facts), ("tests/fuzz/fuzz_x.py",))
        self.assertTrue(tool.needs_definition(FUZZ))
        self.assertEqual(tool.definitions[FUZZ].describe, kind.name)

    def test_a_fuzzer_with_two_targets_names_both(self) -> None:
        first = FuzzTargets(name="libFuzzer targets", languages=frozenset({"C++"}), path=re.compile(r"\.cpp$"))
        second = FuzzTargets(name="atheris targets", languages=frozenset({"C++"}), path=re.compile(r"\.py$"))
        tool = fuzzer(name="f", languages=frozenset({"C++"}), how="f", runs=lambda c, f: None, targets=(first, second))
        self.assertEqual(tool.definitions[FUZZ].describe, "libFuzzer targets or atheris targets")

    def test_fuzzed_provides_runs(self) -> None:
        self.assertEqual(fuzzed().provides, {FUZZ: frozenset({RUNS})})


class RolesTests(unittest.TestCase):
    def test_fuzz_test_directories_are_tests(self) -> None:
        for path in ("fuzz_test/fuzz_tester.cpp", "fuzz_tests/a.rs", "fuzztest/x.go", "fuzz/target.rs"):
            with self.subTest(path=path):
                self.assertEqual(role(path), "test")


PYTHON_PROJECT = {
    "tests/fuzz/fuzz_x.py": "import atheris\natheris.Setup(sys.argv, f)\n",
    "tests/test_p.py": "from hypothesis import given\n",
    "pyproject.toml": "[project]\nname='a'\n",
}


class PythonFuzzingTests(unittest.TestCase):
    def test_atheris_files_are_fuzz_targets_and_hypothesis_files_are_property_tests(self) -> None:
        facts = project_facts(PYTHON_PROJECT)
        kinds = {(t.origin.path, t.kind) for t in facts.of(TestFile)}
        self.assertIn(("tests/fuzz/fuzz_x.py", PYTHON_FUZZ_TARGETS.name), kinds)
        self.assertIn(("tests/test_p.py", PYTHON_PROPERTY_TESTS.name), kinds)
        self.assertNotIn(("tests/test_p.py", PYTHON_FUZZ_TARGETS.name), kinds)

    def test_only_a_call_of_atheris_setup_makes_a_fuzz_target(self) -> None:
        facts = project_facts(
            {
                "a_pattern.py": 'import re\nP = re.compile(r"\\batheris\\.Setup")\n',
                "a_string.py": 'MESSAGE = "call atheris.Setup(argv, f) first"\n',
                "tests/fuzz/fuzz_real.py": (
                    "import atheris\n\nif __name__ == '__main__':\n    atheris.Setup(sys.argv, TestOneInput)\n"
                ),
            }
        )
        targets = {t.origin.path for t in facts.of(TestFile) if t.kind == PYTHON_FUZZ_TARGETS.name}
        self.assertEqual(targets, {"tests/fuzz/fuzz_real.py"})

    def test_python_running_a_fuzz_target_file_is_a_run(self) -> None:
        facts = project_facts(PYTHON_PROJECT)
        self.assertIsNotNone(ATHERIS.claims(command("python tests/fuzz/fuzz_x.py corpus -max_total_time=60"), facts))
        self.assertIsNotNone(ATHERIS.claims(command("python3 -X dev tests/fuzz/fuzz_x.py"), facts))
        self.assertIsNotNone(ATHERIS.claims(command("python3.13 ./tests/fuzz/fuzz_x.py"), facts))
        self.assertIsNone(ATHERIS.claims(command("python -m pytest"), facts))
        self.assertIsNone(ATHERIS.claims(command("python tests/test_p.py"), facts))
        self.assertIsNone(ATHERIS.claims(command("ruby tests/fuzz/fuzz_x.py"), facts))

    def test_coverage_running_a_fuzz_target_file_is_a_run(self) -> None:
        """`coverage run scripts/fuzz.py` runs the fuzz script with Python (#199, black)."""
        facts = project_facts(PYTHON_PROJECT)
        for line in ("coverage run tests/fuzz/fuzz_x.py", "coverage run --branch ./tests/fuzz/fuzz_x.py"):
            with self.subTest(line=line):
                self.assertIsNotNone(ATHERIS.claims(command(line), facts))
        self.assertIsNone(ATHERIS.claims(command("coverage run -m pytest"), facts))
        # A script read from stdin is no fuzz target, whatever its arguments (#913).
        self.assertIsNone(ATHERIS.claims(command("python - tests/fuzz/fuzz_x.py"), facts))
        self.assertIsNotNone(ATHERIS.claims(command("python 'tests\\fuzz\\fuzz_x.py'"), facts))
        moved = replace(command("python ../fuzz/fuzz_x.py"), directory="tests/fuzz")
        self.assertIsNotNone(ATHERIS.claims(moved, facts))
        self.assertIsNone(ATHERIS.claims(command("coverage report"), facts))

    def test_a_path_with_an_unexpanded_shell_variable_is_a_heuristic_run_only_when_it_names_fuzzing(self) -> None:
        facts = project_facts(PYTHON_PROJECT)
        for line in ("python tests/fuzz/${TARGET}", "python tests/FUZZ/${TARGET}"):
            run = ATHERIS.claims(command(line), facts)
            self.assertTrue(run is not None and run.heuristic)
        for line in ("python scripts/${NAME}.py", "python ${SCRIPT}"):
            self.assertIsNone(ATHERIS.claims(command(line), facts))

    def test_a_ci_expression_path_is_a_heuristic_run_only_when_it_names_fuzzing(self) -> None:
        for script, heuristic in (
            ("tests/fuzz/${{ github.event.inputs.target }}", True),
            ("${{ github.event.inputs.fuzz_target }}", True),
            ("${{ github.event.inputs.script }}", False),
        ):
            with self.subTest(script=script):
                files = {**PYTHON_PROJECT, **github_job("ubuntu-latest", f"python {script}")}
                runs = [run for run in project_facts(files).of(ToolRun) if run.tool == ATHERIS.name]
                self.assertEqual([run.heuristic for run in runs], [True] if heuristic else [])


def _kinds(files: dict[str, str]) -> set[tuple[str, str]]:
    return {(t.origin.path, t.kind) for t in project_facts(files).of(TestFile)}


FUZZ_TESTER_REGISTRATION = "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)\n"


class CFuzzingTests(unittest.TestCase):
    def test_llvm_fuzzer_entry_point_is_a_target(self) -> None:
        files = {
            "fuzz_test/t.cpp": 'extern "C" int LLVMFuzzerTestOneInput(const unsigned char*, unsigned long);\n',
            "src/a.cpp": "int main() {}\n",
            "t/p.cpp": "RC_GTEST_PROP(A, b, ()) {}\n",
        }
        kinds = _kinds(files)
        self.assertIn(("fuzz_test/t.cpp", C_FUZZ_TARGETS.name), kinds)
        self.assertNotIn(("src/a.cpp", C_FUZZ_TARGETS.name), kinds)
        self.assertIn(("t/p.cpp", C_PROPERTY_TESTS.name), kinds)

    def test_a_libfuzzer_binary_run_in_ci_is_a_heuristic_run(self) -> None:
        facts = Facts([])
        run = LIBFUZZER.claims(command("./build/fuzz_tester -max_total_time=30"), facts)
        self.assertTrue(run is not None and run.heuristic)
        self.assertIsNotNone(LIBFUZZER.claims(command("build/fuzz_tester corpus/ -runs=1000"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("fuzz_tester -runs=1000"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("./build/fuzz_tester"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("pytest -runs=3"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("cargo fuzz run parse -- -max_total_time=30"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("./bin/jazzer app.jar -runs=100"), facts))

    def test_afl_fuzz_is_a_run(self) -> None:
        self.assertIsNotNone(AFL.claims(command("afl-fuzz -i in -o out -- ./target"), Facts([])))
        self.assertIsNone(AFL.claims(command("afl-gcc a.c"), Facts([])))

    def test_a_ctest_registered_fuzz_target_runs(self) -> None:
        files = {
            **fixture_files("well_configured_cpp"),
            "fuzz_test/CMakeLists.txt": "add_test(NAME other_run COMMAND other_tool crashes/crash-1)\n",
        }
        self.assertEqual(_ctest_entries(files), ())
        files["fuzz_test/CMakeLists.txt"] = "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)\n"
        self.assertEqual(_ctest_entries(files), ("CTest (fuzz_test/CMakeLists.txt): fuzz_tester_run",))

    def test_only_a_registration_with_a_libfuzzer_option_is_a_fuzz_run(self) -> None:
        for registration, counted in (
            ("add_test(NAME fuzz_regression COMMAND parse_fuzzer crashes/crash-1)", False),
            ("add_test(NAME fuzzy_math_test COMMAND math_test)", False),
            ("add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)", True),
            ("add_test(NAME t COMMAND fuzz_tester -runs=1000 corpus)", True),
            ("add_test(NAME t COMMAND fuzz_tester -max_total_time=${FUZZ_SECONDS})", True),
            ("add_test(NAME t COMMAND fuzz_tester ${FUZZ_ARGS})", False),
            ("add_test(NAME t_max_total_time=10 COMMAND fuzz_tester)", False),
        ):
            with self.subTest(registration=registration):
                files = {**fixture_files("well_configured_cpp"), "fuzz_test/CMakeLists.txt": registration + "\n"}
                self.assertEqual(bool(_ctest_entries(files)), counted)

    def test_a_ctest_fuzz_test_does_not_run_without_a_ctest_run(self) -> None:
        files = {
            **fixture_files("well_configured_cpp"),
            **github_job("ubuntu-latest", "cmake --build build"),
            "fuzz_test/CMakeLists.txt": "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)\n",
        }
        self.assertEqual(_ctest_entries(files), ())

    def test_ctest_regexes_choose_the_tests_it_runs(self) -> None:
        for line, counted in (
            ("ctest --test-dir build", True),
            ("cmake --build build --target test", True),
            ("ctest -E fuzz", False),
            ("ctest --exclude-regex fuzz_tester", False),
            ("ctest -LE fuzz", False),
            ("ctest -E unit", True),
            ("ctest -R fuzz_tester", True),
            ("ctest --tests-regex=fuzz", True),
            ("ctest -R unit", False),
            ("ctest -L unit", False),
            ("ctest -L fuzz", True),
            ("ctest -R fuzz -E fuzz_tester", False),
            ("ctest -R fuzz -R unit", False),
            ("ctest -R fuzz_tester -E unit", True),
            ("ctest -R fuzz_tester_run", True),
            ("ctest -E _run", False),
            ("ctest -R ${TESTS}", True),
            ("ctest -R '['", True),
            ("ctest -E unit && ctest -R fuzz", True),
        ):
            with self.subTest(line=line):
                files = {
                    **fixture_files("well_configured_cpp"),
                    **github_job("ubuntu-latest", line),
                    "fuzz_test/CMakeLists.txt": FUZZ_TESTER_REGISTRATION,
                }
                self.assertEqual(bool(_ctest_entries(files)), counted)

    def test_a_replay_only_ctest_registration_is_a_warning(self) -> None:
        files = {
            **MIXED_FILES,
            "CMakeLists.txt": "project(x LANGUAGES CXX)\nenable_testing()\n"
            "add_test(NAME fuzz_regression COMMAND parse_fuzzer crashes/crash-1)\n",
        }
        [answer] = fuzzing("C++", project_facts(files)).units
        self.assertEqual(answer.other_runs, ())
        self.assertIn("no CI configuration runs", judge_fuzzing(answer, allow_unknown=False).message)


def _ctest_entries(files: dict[str, str]) -> tuple[str, ...]:
    facts = project_facts(files)
    return tuple(entry for entry in _run_names(facts, ".", "C++") if entry.startswith("CTest"))


MIXED_FILES = {
    "CMakeLists.txt": "project(x LANGUAGES CXX)\nenable_testing()\n"
    "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=10)\n",
    "fuzz/t.cpp": 'extern "C" int LLVMFuzzerTestOneInput(const unsigned char*, unsigned long) { return 0; }\n',
    "fuzz/fuzz_targets/parse.rs": "fuzz_target!(|data: &[u8]| {});\n",
    "Cargo.toml": "[package]\nname='a'\n",
    **github_job("ubuntu-latest", "cmake -S . -B build && cmake --build build && ctest --test-dir build"),
}


def _fuzz_cmake(settings: str) -> str:
    return (
        f"project(x LANGUAGES CXX)\nenable_testing()\n{settings}"
        "add_test(NAME fuzz_tester_run COMMAND fuzz_tester -max_total_time=${FUZZ_RUNTIME})\n"
    )


class CTestFuzzTimeTests(unittest.TestCase):
    """A CMake variable in the test's command is filled in where the build settles it (#692)."""

    def _time(self, settings: str, *jobs: str, runs_on: str = "ubuntu-latest") -> str:
        workflow = {
            "jobs": {
                f"j{index}": {"runs-on": runs_on, "steps": [{"run": f"{configure}\nctest --test-dir build"}]}
                for index, configure in enumerate(jobs)
            }
        }
        files = {
            "CMakeLists.txt": _fuzz_cmake(settings),
            "fuzz.cpp": "",
            ".github/workflows/ci.yml": json.dumps(workflow),
        }
        [run] = _other(project_facts(files), ".", "C++")
        return run.time

    def test_a_cache_variable_s_default_unless_ci_defines_it(self) -> None:
        cache = 'set(FUZZ_RUNTIME 10 CACHE STRING "seconds")\n'
        plain = "cmake -S . -B build"
        self.assertEqual(self._time(cache, plain), "10 seconds")
        self.assertEqual(self._time(cache, "cmake -S . -B build -DFUZZ_RUNTIME=30"), "30 seconds")
        self.assertEqual(self._time(cache, plain, plain), "10 seconds")
        self.assertEqual(
            self._time("set(FUZZ_RUNTIME 5)\n" + cache, "cmake -S . -B build -DFUZZ_RUNTIME=30"), "5 seconds"
        )

    def test_the_value_the_job_s_os_and_compiler_settle(self) -> None:
        by_os = (
            'if(WIN32)\nset(FUZZ_RUNTIME 30 CACHE STRING "")\nelse()\nset(FUZZ_RUNTIME 10 CACHE STRING "")\nendif()\n'
        )
        self.assertEqual(self._time(by_os, "cmake -S . -B build"), "10 seconds")
        self.assertEqual(self._time(by_os, "cmake -S . -B build", runs_on="windows-latest"), "30 seconds")
        by_compiler = (
            'if(CMAKE_CXX_COMPILER_ID MATCHES "Clang")\nset(FUZZ_RUNTIME 20 CACHE STRING "")\n'
            'else()\nset(FUZZ_RUNTIME 10 CACHE STRING "")\nendif()\n'
        )
        self.assertEqual(self._time(by_compiler, "CXX=clang++ cmake -S . -B build"), "20 seconds")
        self.assertEqual(self._time(by_compiler, "CXX=g++ cmake -S . -B build"), "10 seconds")

    def test_only_the_jobs_running_the_test_settle_it(self) -> None:
        by_os = (
            'if(WIN32)\nset(FUZZ_RUNTIME 30 CACHE STRING "")\nelse()\nset(FUZZ_RUNTIME 10 CACHE STRING "")\nendif()\n'
        )
        workflow = {
            "jobs": {
                "linux": {"runs-on": "ubuntu-latest", "steps": [{"run": "cmake -B build\nctest --test-dir build"}]},
                "windows": {"runs-on": "windows-latest", "steps": [{"run": "cmake -B build"}]},
            }
        }
        files = {"CMakeLists.txt": _fuzz_cmake(by_os), ".github/workflows/ci.yml": json.dumps(workflow)}
        [run] = _other(project_facts(files), ".", "C++")
        self.assertEqual(run.time, "10 seconds")

    def test_the_paths_given_are_its_plain_arguments(self) -> None:
        cmake = "add_test(NAME t COMMAND fuzz_tester -max_total_time=10 corpus ${OUT} -dict=d)\n"
        files = {"CMakeLists.txt": cmake, **github_job("ubuntu-latest", "ctest --test-dir build")}
        [run] = _other(project_facts(files), ".", "C++")
        self.assertEqual(run.given, ("corpus",))

    def test_a_test_outside_the_unit_is_not_its_run(self) -> None:
        files = {
            "lib/CMakeLists.txt": FUZZ_TESTER_REGISTRATION,
            **github_job("ubuntu-latest", "ctest --test-dir build"),
        }
        facts = project_facts(files)
        self.assertEqual(_run_names(facts, "app", "C++"), ())
        self.assertEqual(_run_names(facts, "lib", "C++"), ("CTest (lib/CMakeLists.txt): fuzz_tester_run",))

    def test_only_ctest_s_test_registrations_are_read(self) -> None:
        files = {"CMakeLists.txt": "project(x CXX)\n", **github_job("ubuntu-latest", "ctest --test-dir build")}
        words = ("fuzz_tester_run", "fuzz_tester", "-max_total_time=10")
        origin = Origin(path="CMakeLists.txt")
        for tool, key in (("Other", "test"), ("CTest", "other")):
            with self.subTest(tool=tool, key=key):
                facts = Facts([*project_facts(files), Setting(origin=origin, tool=tool, key=key, value=words)])
                self.assertEqual(_run_names(facts, ".", "C++"), ())
        facts = Facts([*project_facts(files), Setting(origin=origin, tool="CTest", key="test", value=words)])
        self.assertEqual(_run_names(facts, ".", "C++"), ("CTest (CMakeLists.txt): fuzz_tester_run",))

    def test_jobs_that_disagree_or_nothing_setting_it_leave_it_unresolved(self) -> None:
        cache = 'set(FUZZ_RUNTIME 10 CACHE STRING "seconds")\n'
        self.assertEqual(
            self._time(cache, "cmake -S . -B build", "cmake -S . -B build -DFUZZ_RUNTIME=30"), "${FUZZ_RUNTIME} seconds"
        )
        self.assertEqual(self._time("", "cmake -S . -B build"), "${FUZZ_RUNTIME} seconds")


class CTestLanguageTests(unittest.TestCase):
    def test_a_ctest_registration_is_evidence_only_for_the_languages_cmake_builds(self) -> None:
        facts = project_facts(MIXED_FILES)
        results = {
            language: judge_fuzzing(_only_unit(language, facts), allow_unknown=False) for language in ("C++", "Rust")
        }
        self.assertEqual(
            results["C++"],
            Result.warned(
                "fuzz targets in 1 file, run by CTest (CMakeLists.txt): fuzz_tester_run, but the corpus starts "
                "empty on each run",
                KEEP,
                "fuzzing time of CTest (CMakeLists.txt): fuzz_tester_run: 10 seconds",
                cause="core-only",
            ),
        )
        self.assertEqual(
            results["Rust"],
            Result.failed(
                "fuzz targets in 1 file, but no CI configuration runs cargo fuzz run <target> -- -max_total_time=60",
                "run cargo fuzz run <target> -- -max_total_time=60 in CI",
            ),
        )


def _only_unit(language: str, facts: Facts) -> FuzzAnswer:
    [answer] = fuzzing(language, facts).units
    return answer


class RustFuzzingTests(unittest.TestCase):
    def test_fuzz_target_macro_is_a_target(self) -> None:
        files = {
            "fuzz/fuzz_targets/parse.rs": "fuzz_target!(|data: &[u8]| {});\n",
            "src/lib.rs": "pub fn f() { assert!(true); }\n",
            "tests/p.rs": "proptest! { #[test] fn a() { assert!(true); } }\n",
        }
        kinds = _kinds(files)
        self.assertIn(("fuzz/fuzz_targets/parse.rs", RUST_FUZZ_TARGETS.name), kinds)
        self.assertNotIn(("src/lib.rs", RUST_FUZZ_TARGETS.name), kinds)
        self.assertIn(("tests/p.rs", RUST_PROPERTY_TESTS.name), kinds)

    def test_cargo_fuzz_run_is_a_run(self) -> None:
        for line in (
            "cargo fuzz run parse -- -max_total_time=30",
            "cargo +nightly fuzz run parse",
            "cargo afl fuzz -i in -o out target/debug/x",
        ):
            with self.subTest(line=line):
                self.assertIsNotNone(CARGO_FUZZ.claims(command(line), Facts([])))
        for line in ("cargo fuzz build", "cargo test", "cargo fuzz list"):
            with self.subTest(line=line):
                self.assertIsNone(CARGO_FUZZ.claims(command(line), Facts([])))


class GoFuzzingTests(unittest.TestCase):
    def test_fuzz_functions_are_targets_and_tests(self) -> None:
        files = {
            "app_test.go": "func FuzzParse(f *testing.F) { f.Add(1) }\nfunc TestA(t *testing.T) { t.Helper() }\n",
            "go.mod": "module a\n",
        }
        kinds = _kinds(files)
        self.assertIn(("app_test.go", GO_FUZZ_TARGETS.name), kinds)
        self.assertIn(("app_test.go", GO_TEST_FILES.name), kinds)
        self.assertNotIn(("app_test.go", GO_PROPERTY_TESTS.name), kinds)
        plain = _kinds({"b_test.go": "func TestA(t *testing.T) { t.Helper() }\n", "go.mod": "module a\n"})
        self.assertNotIn(("b_test.go", GO_FUZZ_TARGETS.name), plain)

    def test_a_fixture_under_testdata_is_no_test_of_the_module(self) -> None:
        """The go tool ignores testdata/, so Fuzz functions there are fixtures, not tests (#184, golangci-lint)."""
        fixture = "pkg/lint/testdata/fix/in/ctx_test.go"
        kinds = _kinds(
            {
                fixture: "func FuzzX(f *testing.F) { f.Add(1) }\nfunc TestY(t *testing.T) { t.Helper() }\n",
                "go.mod": "module a\n",
            }
        )
        self.assertEqual([kind for path, kind in kinds if path == fixture], [])

    def test_plain_go_test_does_not_fuzz(self) -> None:
        self.assertIsNone(GO_FUZZ.claims(command("go test ./..."), Facts([])))
        self.assertIsNotNone(GO_FUZZ.claims(command("go test -fuzz=Fuzz -fuzztime=30s ."), Facts([])))


def _marks(path: str, text: str, *kinds: TestFiles) -> list[bool]:
    found = _kinds({path: text})
    return [(path, kind.name) in found for kind in kinds]


class JvmFuzzingTests(unittest.TestCase):
    def test_fuzz_tests_are_targets_and_jqwik_properties_are_property_tests(self) -> None:
        target = "class T { @FuzzTest void f(FuzzedDataProvider d) {} }\n"
        self.assertEqual(_marks("src/test/java/T.java", target, JVM_FUZZ_TARGETS, JVM_PROPERTY_TESTS), [True, False])
        classic = "class T { static void fuzzerTestOneInput(byte[] b) {} }\n"
        self.assertEqual(_marks("src/T.kt", classic, JVM_FUZZ_TARGETS), [True])
        prop = "import net.jqwik.api.*;\nclass P { @Property void p() { assert true; } }\n"
        self.assertEqual(_marks("src/test/java/P.java", prop, JVM_FUZZ_TARGETS, JVM_PROPERTY_TESTS), [False, True])
        self.assertEqual(_marks("notes.txt", target, JVM_FUZZ_TARGETS), [False])

    def test_jazzer_runs_by_its_cli_or_by_a_maven_or_gradle_test_with_jazzer_fuzz(self) -> None:
        facts = Facts([])
        self.assertIsNotNone(JAZZER.claims(command("jazzer --cp=a.jar --target_class=T"), facts))
        for line in ("mvn test", "mvn --batch-mode verify -Dtest=T", "./gradlew test", "gradle check"):
            with self.subTest(line=line):
                self.assertIsNotNone(JAZZER.claims(command(line, {"JAZZER_FUZZ": "1"}), facts))
                self.assertIsNone(JAZZER.claims(command(line), facts))
                self.assertIsNone(JAZZER.claims(command(line, {"JAZZER_FUZZ": "0"}), facts))
        self.assertIsNone(JAZZER.claims(command("mvn package", {"JAZZER_FUZZ": "1"}), facts))
        self.assertIsNone(JAZZER.claims(command("make test", {"JAZZER_FUZZ": "1"}), facts))


class JavaScriptFuzzingTests(unittest.TestCase):
    def test_fuzz_exports_are_targets_and_fast_check_tests_are_property_tests(self) -> None:
        self.assertEqual(_marks("fuzz/a.fuzz.js", "module.exports.fuzz = (d) => {};\n", JS_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("fuzz/a.ts", "export function fuzz(d: Buffer) {}\n", JS_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("src/a.test.js", "it.fuzz('x', (d) => {});\n", JS_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("src/a.js", "function fuzzy() {}\n", JS_FUZZ_TARGETS), [False])
        prop = "import fc from 'fast-check';\nfc.assert(fc.property(fc.nat(), () => true));\n"
        self.assertEqual(_marks("src/p.test.js", prop, JS_FUZZ_TARGETS, JS_PROPERTY_TESTS), [False, True])

    def test_jazzer_js_runs_by_its_cli_or_by_jest_with_jazzer_fuzz(self) -> None:
        facts = Facts([])
        self.assertIsNotNone(JAZZER_JS.claims(command("jazzer fuzz/add.fuzz.js -- -max_total_time=30"), facts))
        self.assertIsNotNone(JAZZER_JS.claims(command("jest", {"JAZZER_FUZZ": "1"}), facts))
        self.assertIsNotNone(JAZZER_JS.claims(command("jest", {"JAZZER_FUZZ": "true"}), facts))
        self.assertIsNone(JAZZER_JS.claims(command("jest"), facts))
        self.assertIsNone(JAZZER_JS.claims(command("jest", {"JAZZER_FUZZ": "0"}), facts))
        self.assertIsNone(JAZZER_JS.claims(command("npm audit"), facts))


class DotnetFuzzingTests(unittest.TestCase):
    def test_sharpfuzz_entry_points_are_targets_and_fscheck_tests_are_property_tests(self) -> None:
        self.assertEqual(_marks("fuzz/Program.cs", "Fuzzer.LibFuzzer.Run(x => {});\n", DOTNET_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("fuzz/P.fs", "Fuzzer.OutOfProcess.Run(f)\n", DOTNET_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("src/A.cs", "Fuzzer.Run(f);\n", DOTNET_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("src/A.cs", "class A {}\n", DOTNET_FUZZ_TARGETS), [False])
        prop = "[Property] public void P() { Prop.ForAll(g, f); }\n"
        self.assertEqual(_marks("tests/P.cs", prop, DOTNET_FUZZ_TARGETS, DOTNET_PROPERTY_TESTS), [False, True])

    def test_sharpfuzz_runs_by_libfuzzer_dotnet_or_afl_on_a_dotnet_target(self) -> None:
        facts = Facts([])
        for line in (
            "libfuzzer-dotnet --target_path=x -max_total_time=30",
            "afl-fuzz -i in -o out -- dotnet bin/App.Fuzz.dll",
            "afl-fuzz -i in -o out -- dotnet run --project Fuzz",
        ):
            with self.subTest(line=line):
                self.assertIsNotNone(SHARPFUZZ.claims(command(line), facts))
        self.assertIsNone(SHARPFUZZ.claims(command("dotnet test"), facts))


class SwiftFuzzingTests(unittest.TestCase):
    def test_the_libfuzzer_entry_point_is_a_target_and_swiftcheck_tests_are_property_tests(self) -> None:
        main = '@_cdecl("LLVMFuzzerTestOneInput")\npublic func f(_ d: UnsafePointer<UInt8>, _ n: Int) -> CInt { 0 }\n'
        self.assertEqual(_marks("Sources/F/main.swift", main, SWIFT_FUZZ_TARGETS), [True])
        self.assertEqual(_marks("Sources/A/a.swift", "func f() {}\n", SWIFT_FUZZ_TARGETS), [False])
        prop = 'import SwiftCheck\nproperty("p") <- forAll { (x: Int) in true }\n'
        self.assertEqual(_marks("Tests/P.swift", prop, SWIFT_FUZZ_TARGETS, SWIFT_PROPERTY_TESTS), [False, True])

    def test_a_product_under_build_with_a_libfuzzer_option_is_a_heuristic_run(self) -> None:
        facts = Facts([])
        run = SWIFT_LIBFUZZER.claims(command(".build/debug/AppFuzz -max_total_time=30"), facts)
        self.assertTrue(run is not None and run.heuristic)
        self.assertIsNotNone(SWIFT_LIBFUZZER.claims(command(".build/release/AppFuzz corpus -runs=100"), facts))
        self.assertIsNone(SWIFT_LIBFUZZER.claims(command(".build/debug/AppFuzz"), facts))
        self.assertIsNone(SWIFT_LIBFUZZER.claims(command("./other/AppFuzz -max_total_time=30"), facts))
        build = "swift build -Xswiftc -sanitize=fuzzer --product AppFuzz"
        self.assertIsNone(SWIFT_LIBFUZZER.claims(command(build), facts))


def _verdicts(files: dict[str, str], *languages: str) -> dict[str, str]:
    """What the fuzz-testing policy says for each of `languages`, as its message."""
    facts = project_facts(files)
    return {language: judge_fuzzing(_only_unit(language, facts), allow_unknown=False).message for language in languages}


JAVA_TARGET = {
    "src/test/java/T.java": "class T { @FuzzTest void f(FuzzedDataProvider d) {} }\n",
    "pom.xml": "<project/>\n",
}
JS_TARGET = {"fuzz/a.fuzz.js": "module.exports.fuzz = (d) => {};\n", "package.json": "{}\n"}
CPP_TARGET = {
    "fuzz/t.cpp": 'extern "C" int LLVMFuzzerTestOneInput(const unsigned char*, unsigned long) { return 0; }\n',
    "CMakeLists.txt": "project(x LANGUAGES CXX)\n",
}
DOTNET_TARGET = {
    "fuzz/Program.cs": "Fuzzer.LibFuzzer.Run(x => {});\n",
    "App.csproj": "<Project/>\n",
}


class MixedProjectFuzzingTests(unittest.TestCase):
    """A run of one language's fuzzer is not credited to another language's."""

    def assert_runs(self, files: dict[str, str], line: str, runs: str, never: str) -> None:
        files = {**files, **github_job("ubuntu-latest", line)}
        found = _verdicts(files, runs, never)
        self.assertTrue(found[runs].startswith("fuzz targets in 1 file, run by "), found[runs])
        self.assertIn("no CI configuration runs", found[never])

    def test_jazzer_js_is_not_a_jvm_jazzer_run(self) -> None:
        self.assert_runs({**JAVA_TARGET, **JS_TARGET}, "npx jazzer fuzz/a.fuzz.js", "JavaScript", "Java")

    def test_a_jvm_jazzer_run_names_a_class_or_a_jar(self) -> None:
        facts = Facts([])
        for line in (
            "jazzer --cp=a.jar --target_class=T",
            "jazzer -cp a.jar T",
            "jazzer app.jar",
            "jazzer --classpath x",
        ):
            with self.subTest(line=line):
                self.assertIsNotNone(JAZZER.claims(command(line), facts))
                self.assertIsNone(JAZZER_JS.claims(command(line), facts))
        self.assertIsNone(JAZZER.claims(command("jazzer fuzz/a.fuzz.js"), facts))
        self.assertIsNone(JAZZER_JS.claims(command("jazzer"), facts))
        self.assertIsNotNone(JAZZER_JS.claims(command("jazzer fuzz/a.mts"), facts))

    def test_a_gradle_build_with_jazzer_fuzz_runs_the_fuzz_tests(self) -> None:
        self.assertIsNotNone(JAZZER.claims(command("./gradlew build", {"JAZZER_FUZZ": "1"}), Facts([])))

    def test_an_afl_run_of_a_native_target_is_not_a_dotnet_run(self) -> None:
        self.assert_runs({**CPP_TARGET, **DOTNET_TARGET}, "afl-fuzz -i in -o out -- ./build/t", "C++", "C#")

    def test_an_afl_run_of_a_dotnet_target_is_not_a_native_run(self) -> None:
        self.assert_runs(
            {**CPP_TARGET, **DOTNET_TARGET}, "afl-fuzz -i in -o out -- dotnet bin/App.Fuzz.dll", "C#", "C++"
        )
        self.assert_runs({**CPP_TARGET, **DOTNET_TARGET}, "afl-fuzz -i in -o out -- bin/App.Fuzz.dll", "C#", "C++")

    def test_sharpfuzz_and_dotnet_fuzz_are_not_runs(self) -> None:
        facts = Facts([])
        for line in ("sharpfuzz a.dll", "dotnet fuzz", "afl-fuzz -i in -o out"):
            with self.subTest(line=line):
                self.assertIsNone(SHARPFUZZ.claims(command(line), facts))

    def test_a_swift_product_is_not_a_native_libfuzzer_run(self) -> None:
        files = {
            **CPP_TARGET,
            "Package.swift": "// swift-tools-version:5.9\n",
            "Sources/AFuzz/main.swift": '@_cdecl("LLVMFuzzerTestOneInput")\npublic func f() {}\n',
        }
        files = {**files, **github_job("ubuntu-latest", ".build/debug/AFuzz -max_total_time=30")}
        found = _verdicts(files, "Swift", "C++")
        self.assertTrue(found["Swift"].startswith("fuzz targets in 1 file, run by "), found["Swift"])
        self.assertIn("no CI configuration runs", found["C++"])

    def test_a_launched_command_is_not_a_native_libfuzzer_run(self) -> None:
        facts = Facts([])
        for line in ("npx jazzer fuzz/a.fuzz.js -- -max_total_time=30", "uv run fuzz -max_total_time=30"):
            with self.subTest(line=line):
                self.assertIsNone(LIBFUZZER.claims(command(line), facts))
        self.assertIsNone(LIBFUZZER.claims(command(".build/debug/AFuzz -max_total_time=30"), facts))
        self.assertIsNone(LIBFUZZER.claims(command("python fuzz.py -max_total_time=30"), facts))


class FuzzAnswerToolsTests(unittest.TestCase):
    def test_tools_ran_are_the_fuzzers_ci_ran(self) -> None:
        answer = FuzzAnswer(
            tools=ToolAnswer(
                aspect=FUZZ,
                language="Python",
                unit=".",
                level=RUNS,
                answer=Answer.YES,
                runs=(Ran(name="atheris", levels=frozenset({RUNS})),),
            ),
            property_files=(),
            other_runs=("google/clusterfuzzlite/actions/run_fuzzers",),
        )
        self.assertEqual(answer.tools_ran(), ("atheris",))


def _judged(files: dict[str, str], language: str = "C++", *, allow_unknown: bool = False) -> Result:
    return judge_fuzzing(_only_unit(language, project_facts(files)), allow_unknown=allow_unknown)


CPP_RUN = "./build/fuzz corpus -max_total_time=60"
CFL = "google/clusterfuzzlite/actions/run_fuzzers@v1"


class FuzzCorpusTests(unittest.TestCase):
    """fuzz-testing's rest: a corpus kept between runs, or continuous fuzzing (#557)."""

    def test_targets_run_from_an_empty_corpus_warn_and_show_the_fuzzing_time(self) -> None:
        result = _judged({**CPP_TARGET, **workflow_steps("mkdir -p corpus", CPP_RUN)})
        self.assertEqual(
            result,
            Result.warned(
                "fuzz targets in 1 file, run by libFuzzer, but the corpus starts empty on each run",
                KEEP,
                "fuzzing time of ./build/fuzz corpus: 60 seconds",
                cause="core-only",
            ),
        )

    def test_a_committed_seed_corpus_the_run_is_given_passes(self) -> None:
        result = _judged({**CPP_TARGET, "corpus/seed1": "GET /\n", **workflow_steps(CPP_RUN)})
        self.assertEqual(
            result,
            Result.passed(
                "fuzz targets in 1 file, run by libFuzzer",
                "corpus: committed seed corpus corpus",
                "fuzzing time of ./build/fuzz corpus: 60 seconds",
            ),
        )

    def test_seed_inputs_name_a_committed_corpus(self) -> None:
        line = "./build/fuzz -seed_inputs=seeds/http,seeds/none -runs=1000"
        result = _judged({**CPP_TARGET, "seeds/http/a": "x", **workflow_steps(line)})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("corpus: committed seed corpus seeds/http", result.details)
        self.assertIn("fuzzing time of ./build/fuzz: 1000 runs", result.details)

    def test_a_seed_input_is_all_after_the_first_equals_sign(self) -> None:
        line = "./build/fuzz -seed_inputs=seeds/a=b -runs=10"
        result = _judged({**CPP_TARGET, "seeds/a=b/x": "x", **workflow_steps(line)})
        self.assertIn("corpus: committed seed corpus seeds/a=b", result.details)

    def test_an_option_or_a_listing_file_is_no_corpus_directory(self) -> None:
        """libFuzzer reads `-word` as a flag and `@file` as a list of inputs, whatever folders the repository has."""
        line = "./build/fuzz -seeds -seed_inputs=@seeds -runs=10"
        result = _judged({**CPP_TARGET, "-seeds/a": "x", "@seeds/a": "x", **workflow_steps(line)})
        self.assertEqual(result.status, Status.WARN)

    def test_only_a_fuzzer_s_own_program_takes_corpus_directories(self) -> None:
        """Jazzer.js under jest: jest's arguments select tests, not corpus directories (policy/fuzzing.toml)."""
        jest = {"run": "npx jest testdata", "env": {"JAZZER_FUZZ": "1"}}
        own = {**JS_TARGET, "testdata/a": "x", **workflow_steps("npx jazzer fuzz/a.fuzz.js testdata")}
        self.assertEqual(_judged(own, "JavaScript").status, Status.PASS)
        self.assertEqual(
            _judged({**JS_TARGET, "testdata/a": "x", **workflow_steps(jest)}, "JavaScript").status, Status.WARN
        )

    def test_a_directory_holding_fuzz_targets_is_no_corpus(self) -> None:
        result = _judged({**CPP_TARGET, **workflow_steps("./build/fuzz fuzz -max_total_time=60")})
        self.assertEqual(result.status, Status.WARN)

    def test_a_corpus_restored_by_a_cache_in_the_same_job_passes(self) -> None:
        cache = {"uses": "actions/cache@v4", "with": {"path": "corpus\n", "key": "fuzz-corpus"}}
        result = _judged({**CPP_TARGET, **workflow_steps(cache, "mkdir -p corpus", CPP_RUN)})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("corpus: corpus corpus restored by actions/cache", result.details)

    def test_a_cache_s_other_paths_are_skipped(self) -> None:
        """Blank lines, home and absolute paths are no corpus in the repository."""
        cache = {"uses": "actions/cache@v4", "with": {"path": "~/.cache/pip\n\n/tmp/x\ncorpus\n", "key": "fuzz"}}
        result = _judged({**CPP_TARGET, **workflow_steps(cache, "mkdir -p corpus", CPP_RUN)})
        self.assertIn("corpus: corpus corpus restored by actions/cache", result.details)

    def test_a_corpus_outside_the_repository_is_no_committed_corpus(self) -> None:
        for line in ("./build/fuzz /corpus -runs=10", "./build/fuzz $CORPUS -runs=10"):
            with self.subTest(line=line):
                self.assertEqual(
                    _judged({**CPP_TARGET, "corpus/seed1": "x", **workflow_steps(line)}).status, Status.WARN
                )

    def test_another_language_s_seed_inputs_seed_nothing(self) -> None:
        go_seeded = (
            'func FuzzParse(f *testing.F) {\n\tf.Add([]byte("a"))\n\tf.Fuzz(func(t *testing.T, b []byte) {})\n}\n'
        )
        files = {
            "fuzz/fuzz_targets/parse.rs": "fuzz_target!(|data: &[u8]| {});\n",
            "Cargo.toml": "[package]\nname='a'\n",
            "go.mod": "module a\n",
            "a_test.go": go_seeded,
            **workflow_steps("cargo fuzz run parse -- -runs=10", "go test -fuzz=FuzzParse -fuzztime 30s ./..."),
        }
        self.assertEqual(_judged(files, "Rust").status, Status.WARN)
        self.assertIn("corpus: seed inputs in a_test.go", _judged(files, "Go").details)

    def test_a_cache_of_another_path_keeps_nothing(self) -> None:
        cache = {"uses": "actions/cache@v4", "with": {"path": "build", "key": "build"}}
        self.assertEqual(_judged({**CPP_TARGET, **workflow_steps(cache, CPP_RUN)}).status, Status.WARN)

    def test_clusterfuzzlite_batch_mode_fuzzes_continuously(self) -> None:
        batch = {"uses": CFL, "with": {"mode": "batch", "fuzz-seconds": "3600"}}
        result = _judged({**CPP_TARGET, **workflow_steps(batch)})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn(f"corpus: ClusterFuzzLite batch fuzzing ({GITHUB_WORKFLOW})", result.details)
        self.assertIn(f"fuzzing time of ClusterFuzzLite ({GITHUB_WORKFLOW}): 3600 seconds", result.details)

    def test_clusterfuzzlite_batch_mode_counts_on_a_schedule_but_not_by_hand(self) -> None:
        batch = {"runs-on": "ubuntu-latest", "steps": [{"uses": CFL, "with": {"mode": "batch"}}]}
        for on, status in ((["schedule"], Status.PASS), ("workflow_dispatch", Status.WARN)):
            workflow = {".github/workflows/batch.yml": json.dumps({"on": on, "jobs": {"batch": batch}})}
            with self.subTest(on=on):
                files = {**CPP_TARGET, **workflow, **workflow_steps("./build/fuzz -max_total_time=60")}
                self.assertEqual(_judged(files).status, status)

    def test_clusterfuzzlite_code_change_mode_alone_warns_and_shows_its_default_time(self) -> None:
        result = _judged({**CPP_TARGET, **workflow_steps({"uses": CFL, "with": {"mode": "code-change"}})})
        self.assertEqual(result.status, Status.WARN)
        self.assertIn(
            f"fuzzing time of ClusterFuzzLite ({GITHUB_WORKFLOW}): not set (600 seconds by default)", result.details
        )

    def test_clusterfuzzlite_corpus_storage_keeps_the_corpus(self) -> None:
        step = {"uses": CFL, "with": {"storage-repo": "https://github.com/o/corpus.git"}}
        self.assertEqual(_judged({**CPP_TARGET, **workflow_steps(step)}).status, Status.PASS)

    def test_cifuzz_reads_the_oss_fuzz_corpus_only_shown_by_its_badge(self) -> None:
        cifuzz = {"uses": "google/oss-fuzz/infra/cifuzz/actions/run_fuzzers@master", "with": {"fuzz-seconds": "300"}}
        files = {**CPP_TARGET, **workflow_steps(cifuzz)}
        self.assertEqual(_judged(files).status, Status.UNKNOWN)
        self.assertEqual(_judged(files, allow_unknown=True).status, Status.WARN)
        badge = "![fuzzing](https://oss-fuzz-build-logs.storage.googleapis.com/badges/x.svg)\n"
        result = _judged({**files, "README.md": badge})
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("corpus: OSS-Fuzz (README.md badge)", result.details)

    def test_cargo_fuzz_reads_its_committed_corpus_directory_itself(self) -> None:
        files = {
            "fuzz/fuzz_targets/parse.rs": "fuzz_target!(|data: &[u8]| {});\n",
            "Cargo.toml": "[package]\nname='a'\n",
            **workflow_steps("cargo fuzz run parse -- -max_total_time=30"),
        }
        warned = _judged(files, "Rust")
        self.assertEqual(warned.status, Status.WARN)
        self.assertIn("fuzzing time of cargo fuzz run parse: 30 seconds", warned.details)
        passed = _judged({**files, "fuzz/corpus/parse/seed": "x"}, "Rust")
        self.assertIn("corpus: committed seed corpus fuzz/corpus", passed.details)

    def test_atheris_reads_the_corpus_whichever_python_runs_it(self) -> None:
        """Any interpreter atheris runs under gives its plain arguments as corpus directories (#941)."""
        for python in ("python", "python3.13", "pypy3", "py", "coverage run"):
            with self.subTest(python=python):
                run = workflow_steps(f"{python} tests/fuzz/fuzz_x.py corpus -runs=10")
                result = _judged({**PYTHON_PROJECT, "corpus/seed": "x", **run}, "Python")
                self.assertIn("corpus: committed seed corpus corpus", result.details)

    def test_go_seeds_given_in_code_or_testdata_are_a_seed_corpus(self) -> None:
        files = {"go.mod": "module a\n", **workflow_steps("go test -fuzz=FuzzParse -fuzztime 30s ./...")}
        plain = "func FuzzParse(f *testing.F) { f.Fuzz(func(t *testing.T, b []byte) {}) }\n"
        seeded = 'func FuzzParse(f *testing.F) {\n\tf.Add([]byte("a"))\n}\n'
        warned = _judged({**files, "a_test.go": plain}, "Go")
        self.assertEqual(warned.status, Status.WARN)
        self.assertIn("fuzzing time of go test: 30s", warned.details)
        self.assertIn("corpus: seed inputs in a_test.go", _judged({**files, "a_test.go": seeded}, "Go").details)
        testdata = {**files, "a_test.go": plain, "testdata/fuzz/FuzzParse/seed": "go test fuzz v1\n"}
        self.assertIn("corpus: committed seed corpus testdata/fuzz", _judged(testdata, "Go").details)


class FuzzTimeTests(unittest.TestCase):
    def test_the_first_time_option_is_shown_as_its_table_reads_it(self) -> None:
        cases = {
            ("-max_total_time=60",): "60 seconds",
            ("-runs=100",): "100 runs",
            ("-fuzztime", "1m"): "1m",
            ("--fuzztime=100x",): "100x",
            ("-dict=d.txt",): NOT_SET,
            ("-fuzztime",): NOT_SET,
        }
        for words, shown in cases.items():
            with self.subTest(words=words):
                self.assertEqual(fuzz_time(words), shown)
