from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import ClassVar

from project_validator.build_systems.cmake.build import built_targets
from project_validator.checks.tests_run import _answers, tests_run
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Command, Facts, Unknown
from project_validator.facts.roles import fixture_directory
from project_validator.facts.testing import RUNS, TEST
from project_validator.policy.testing import judge_tests
from project_validator.questions import Answer
from project_validator.questions.tooling import ToolAnswer, tool_answer
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    NON_CMAKE_C_FAMILY_LAYOUTS,
    OUTSIDE_TRIGGER,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    assert_in_ci,
    c_family_layouts_built_with,
    ci_running,
    github_job,
    make_context,
    run_as,
    run_in_every_layout,
    run_in_layout,
    temp_project,
    workflow_steps,
)

NO_C_TESTS = (
    "no tests found (tests Automake's make check runs (TESTS or check_PROGRAMS in Makefile.am), "
    "tests defined by Bazel test rules (cc_test, swift_test, sh_test, …) in BUILD files, "
    "tests registered with CTest (enable_testing(), then add_test or a *_discover_tests call), "
    "test executables (add_executable of test sources) that a custom target or CI runs or "
    "tests registered with Meson's test() in meson.build)"
)
NOT_RUN_C = "but no CI configuration runs make check, bazel test, ctest, a test executable or meson test"


RUN_C = "run them in CI with make check, bazel test, ctest, a test executable or meson test"
ADD_C = f"add tests{NO_C_TESTS.removeprefix('no tests found')}, and {RUN_C}"
RUN_PYTHON = "run them in CI with pytest, unittest or nox"
CTEST_TESTS = "tests registered with CTest (enable_testing(), then add_test or a *_discover_tests call)"
PYTHON_TESTS = "test_*.py, *_test.py or tests/*_tests.py files"
UNITTEST_CASES = "unittest.TestCase classes in other .py files"


class CtestRunsTests(unittest.TestCase):
    def _run(self, files: dict[str, str], options: Options | None = None) -> Result:
        return run_in_every_layout(self, tests_run, files, c_family_layouts_built_with(tests_run, "CMake"), options)

    def test_declares_the_languages_it_judges(self) -> None:
        # Profiles and plugins add languages, so only the stable ones are pinned.
        self.assertLessEqual(C_FAMILY | {"Python", "Rust"}, tests_run.languages)
        self.assertIn("ctest-runs", tests_run.aliases)

    def test_passes_when_tests_are_registered_and_run_in_ci(self) -> None:
        self.assertEqual(self._run(WELL_CONFIGURED), Result.passed(f"{CTEST_TESTS}: 2 files, run by ctest"))

    def test_a_project_without_a_build_system_has_no_registered_tests(self) -> None:
        layouts = tuple(layout for layout in NON_CMAKE_C_FAMILY_LAYOUTS if not layout.build_systems)
        result = run_in_every_layout(self, tests_run, {"main.cpp": ""}, layouts)
        self.assertEqual(result, Result.failed(NO_C_TESTS, ADD_C))

    def test_fails_when_ctest_is_never_enabled_or_registers_nothing(self) -> None:
        for files in (
            BARE_PROJECT,
            {"CMakeLists.txt": "add_test(NAME t COMMAND t)\n"},
            {"CMakeLists.txt": "enable_testing()\n# add_test(NAME t COMMAND t)\n"},
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(files), Result.failed(NO_C_TESTS, ADD_C))

    def test_a_ctest_test_that_runs_nothing_is_no_test(self) -> None:
        """A test whose command is a no-op, such as `cmake -E echo ok`, tests nothing (pybind11, upstream #480)."""
        commands = {
            "true": "true",
            "/bin/true": "/bin/true",
            "echo ok": "echo ok",
            "printf ok": "printf ok",
            ":": ":",
            "${CMAKE_COMMAND} -E echo ok": "cmake -E echo ok",
            "${CMAKE_COMMAND} -E true": "cmake -E true",
        }
        for command, shown in commands.items():
            with self.subTest(command=command):
                cmake = {"CMakeLists.txt": f"enable_testing()\nadd_test(NAME fake COMMAND {command})\n"}
                result = self._run({**cmake, **github_job("ubuntu-latest", "ctest")})
                self.assertEqual(
                    result.message,
                    f"{NO_C_TESTS}; not counted: CMakeLists.txt:2:1 (add_test): the CTest test fake runs `{shown}`, "
                    "which tests nothing",
                )
        # Another cmake mode, cmake with no mode, and another program's `-E`: real tests.
        for command in ("${CMAKE_COMMAND} -E env X=1 t", "${CMAKE_COMMAND} -E", "t -E echo"):
            with self.subTest(command=command):
                real = {"CMakeLists.txt": f"enable_testing()\nadd_test(NAME t COMMAND {command})\n"}
                self.assertEqual(self._run({**real, **github_job("ubuntu-latest", "ctest")}).status, Status.PASS)

    def test_fails_when_ci_never_runs_ctest(self) -> None:
        cmake = {"CMakeLists.txt": "include(CTest)\ncatch_discover_tests(tests)\n"}
        result = self._run({**cmake, **github_job("ubuntu-latest", "cmake --build build")})
        self.assertEqual(
            result,
            Result.failed(f"{CTEST_TESTS}: 1 file, {NOT_RUN_C}", RUN_C),
        )

    def test_passes_when_any_ci_provider_runs_ctest(self) -> None:
        cmake = {"CMakeLists.txt": "include(CTest)\nadd_test(NAME t COMMAND t)\n"}
        for provider in CI_FILES:
            for command in (
                "ctest --test-dir build",
                "cmake --build build --target test",
                "cmake --build build -t test",
                "cmake --build build --target RUN_TESTS",
                "cmake --build build --target all test",
                "cmake --build build -t all -t test",
                "cmake --workflow ci",
            ):
                with self.subTest(ci=provider, command=command):
                    status = Status.UNKNOWN if provider in OUTSIDE_TRIGGER else Status.PASS
                    self.assertEqual(self._run({**cmake, **ci_running(provider, command)}).status, status)


class BuiltTargetsTests(unittest.TestCase):
    def test_the_targets_after_each_target_option_up_to_the_next_option(self) -> None:
        """`cmake --build` builds every target named, else `all` (#846)."""
        found = {
            ("cmake", "--build", "b", "--target", "a", "test", "-j", "4"): ["a", "test"],
            ("cmake", "--build", "b", "-t", "a", "--verbose", "-t", "test"): ["a", "test"],
            ("cmake", "--build", "b", "--target"): ["all"],
            ("cmake", "--build", "b"): ["all"],
        }
        for argv, expected in found.items():
            with self.subTest(argv=argv):
                self.assertEqual(built_targets(argv), expected)


class BuildFolderElsewhereTests(unittest.TestCase):
    """A build folder configured from the project is the project's wherever it is (upstream #770)."""

    CMAKE: ClassVar[dict[str, str]] = {"CMakeLists.txt": "enable_testing()\nadd_test(NAME t COMMAND t)\n"}

    def _status(self, *steps: str) -> Status:
        files = {**self.CMAKE, **github_job("ubuntu-latest", *steps)}
        return run_in_every_layout(self, tests_run, files, c_family_layouts_built_with(tests_run, "CMake")).status

    def test_tests_run_in_a_build_folder_outside_the_workspace_count(self) -> None:
        configured = ("cmake -S . -B /tmp/build", "cmake --build /tmp/build")
        for steps in (
            (*configured, "cd /tmp/build && ctest"),
            (*configured, "cd /tmp/build && cmake --build . --target test"),
            ('mkdir /tmp/build && cd /tmp/build && cmake "$GITHUB_WORKSPACE" && make && ctest',),
            ("mkdir -p /tmp/b", 'cd /tmp/b && cmake -S "$GITHUB_WORKSPACE" -B .', "cd /tmp/b && ctest"),
            ('cd /tmp/b && cmake "$GITHUB_WORKSPACE/"', "cd /tmp/b && ctest"),
            ("cmake -S . -B/tmp/build", "cd /tmp/build && ctest"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self._status(*steps), Status.PASS)

    def test_a_folder_outside_that_the_project_does_not_configure_is_not_the_project_s(self) -> None:
        for steps in (
            ("cmake -S . -B /tmp/build", "cd /tmp/other && ctest"),
            ("cd /tmp/build && cmake /opt/dep && ctest",),
            ("cmake -S . -B/tmp/other", "cd /tmp/build && ctest"),
            ('cd /tmp/build && cmake "$GITHUB_WORKSPACE" -B /tmp/other', "cd /tmp/build && ctest"),
            ("cd .. && ctest",),
            ("cmake -S . -b /tmp/build", "cd /tmp/build && ctest"),
            ("cmake -S . -DOUT=/tmp/build -B", "cd /tmp/build && ctest"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self._status(*steps), Status.FAIL)


class OwnCloneTests(unittest.TestCase):
    """OpenStudio's self-hosted job keeps a clone and checks the change out there (#771): that folder is the project."""

    CLONE = "/github/home/Ubuntu/OpenStudio"
    FETCH = 'git fetch origin "+refs/pull/$PR/head:refs/remotes/origin/pr/$PR" && git checkout "origin/pr/$PR"'

    def _status(self, checkout: str, clone: str = CLONE) -> Status:
        # A preset's tree is named nowhere: only the clone being the project places `build` in it.
        steps = (
            f"cd {clone} && {checkout}",
            f"cd {self.CLONE} && cmake --preset conan-release",
            f"cd {self.CLONE}/build && ninja && ctest",
        )
        files = {**BuildFolderElsewhereTests.CMAKE, **github_job("ubuntu-latest", *steps)}
        return run_in_every_layout(self, tests_run, files, c_family_layouts_built_with(tests_run, "CMake")).status

    def test_tests_run_where_the_job_checks_the_change_out_count(self) -> None:
        self.assertEqual(self._status(self.FETCH), Status.PASS)
        for checkout in (
            "git checkout ${{ github.sha }}",
            "git fetch origin ${{ github.event.pull_request.head.sha }}",
        ):
            with self.subTest(checkout=checkout):
                self.assertEqual(self._status(checkout), Status.PASS)

    def test_a_folder_where_no_change_is_checked_out_is_not_the_project(self) -> None:
        self.assertEqual(self._status("git fetch origin main"), Status.FAIL)
        self.assertEqual(self._status(self.FETCH, "/opt/other"), Status.FAIL)
        # A fetch in the workspace makes no folder outside it the project.
        steps = (
            self.FETCH,
            f"cd {self.CLONE} && cmake --preset conan-release",
            f"cd {self.CLONE}/build && ninja && ctest",
        )
        files = {**BuildFolderElsewhereTests.CMAKE, **github_job("ubuntu-latest", *steps)}
        layouts = c_family_layouts_built_with(tests_run, "CMake")
        self.assertEqual(run_in_every_layout(self, tests_run, files, layouts).status, Status.FAIL)


class TestTargetTests(unittest.TestCase):
    """The `test` target of a CMake build tree runs CTest, whichever generator builds it (upstream #798)."""

    def _result(self, *steps: str) -> Result:
        files = {**BuildFolderElsewhereTests.CMAKE, **github_job("ubuntu-latest", "cmake -S . -B build", *steps)}
        return run_in_every_layout(self, tests_run, files, c_family_layouts_built_with(tests_run, "CMake"))

    def test_make_or_ninja_test_in_a_cmake_build_tree_runs_ctest(self) -> None:
        for step in ("cd build && make test", "make -C build test", "cd build && ninja test", "ninja -C build test"):
            with self.subTest(step=step):
                result = self._result(step)
                self.assertEqual(result.status, Status.PASS)
                self.assertIn("ctest", result.message)
                self.assertNotIn("meson", result.message)

    def test_the_test_target_of_a_tree_configured_where_it_runs_runs_ctest(self) -> None:
        """`cd build && cmake ..` makes `build` a CMake build tree, though no `-B` names it."""
        configure = "mkdir build && cd build && cmake .."
        for step, status in (("cd build && make test", Status.PASS), ("cd elsewhere && make test", Status.FAIL)):
            with self.subTest(step=step):
                files = {**BuildFolderElsewhereTests.CMAKE, **github_job("ubuntu-latest", configure, step)}
                layouts = c_family_layouts_built_with(tests_run, "CMake")
                self.assertEqual(run_in_every_layout(self, tests_run, files, layouts).status, status)

    def test_another_target_or_folder_runs_no_tests(self) -> None:
        for step in ("cd build && make all", "cd other && make test"):
            with self.subTest(step=step):
                self.assertEqual(self._result(step).status, Status.FAIL)


class MesonTestsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        layouts = c_family_layouts_built_with(tests_run, "Meson")
        self.assertTrue(layouts)
        return run_in_every_layout(self, tests_run, files, layouts)

    def test_fails_when_meson_registers_no_tests(self) -> None:
        self.assertEqual(self._run({}), Result.failed(NO_C_TESTS, ADD_C))

    def test_commented_out_or_other_calls_do_not_count(self) -> None:
        result = self._run({"tests/meson.build": "# test('unit', exe)\nunittest_exe = executable('t', 't.cpp')\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_fails_when_ci_never_runs_meson_test(self) -> None:
        result = self._run({"tests/meson.build": "test('unit', executable('t', 't.cpp'))\n"})
        meson = "tests registered with Meson's test() in meson.build"
        self.assertEqual(
            result,
            Result.failed(f"{meson}: 1 file, {NOT_RUN_C}", RUN_C),
        )

    def test_a_meson_build_folder_outside_the_workspace_is_the_project_s(self) -> None:
        """As a CMake one is (upstream #770)."""
        files = {"tests/meson.build": "test('unit', exe)\n"}
        for setup, status in (
            ("meson setup /tmp/build", Status.PASS),
            ("meson setup --wipe /tmp/build", Status.PASS),
            ("meson setup --buildtype release -Dx=1 /tmp/build", Status.PASS),
            ("meson setup --buildtype /tmp/build", Status.FAIL),
            ("meson configure /tmp/build", Status.FAIL),
            ("cmake setup /tmp/build", Status.FAIL),
        ):
            with self.subTest(setup=setup):
                steps = github_job("ubuntu-latest", setup, "cd /tmp/build && meson test")
                self.assertEqual(self._run({**files, **steps}).status, status)

    def test_passes_when_ci_runs_meson_test(self) -> None:
        for command in ("meson test -C build", "ninja -C build test"):
            with self.subTest(command=command):
                files = {"tests/meson.build": "test('unit', exe)\n", **github_job("ubuntu-latest", command)}
                self.assertEqual(self._run(files).status, Status.PASS)


class PythonTestsRunTests(unittest.TestCase):
    def _run(self, files: dict[str, str], options: Options | None = None) -> Result:
        return run_as(self, tests_run, files, PYTHON, options=options)

    def test_passes_when_tests_exist_and_any_ci_runs_them(self) -> None:
        tests = {"tests/test_app.py": "", "app/io_test.py": ""}
        # unittest discovers test*.py alone (#889).
        unittest_tests = {"tests/test_app.py": "", "app/test_io.py": ""}
        for provider in CI_FILES:
            for runner, name in (("python -m pytest", "pytest"), ("python -m unittest discover", "unittest")):
                with self.subTest(ci=provider, runner=runner):
                    found = tests if name == "pytest" else unittest_tests
                    result = self._run({**found, **ci_running(provider, runner)})
                    assert_in_ci(self, provider, result, Result.passed(f"{PYTHON_TESTS}: 2 files, run by {name}"))
            with self.subTest(ci=provider, runner="nox"):
                result = self._run({**tests, **ci_running(provider, "nox -s tests")})
                assert_in_ci(self, provider, result, Result.passed(f"{PYTHON_TESTS}: 2 files, run by nox"))

    def test_coverage_run_runs_the_module_it_names(self) -> None:
        tests = {"tests/test_app.py": ""}
        for command, status in (
            ("coverage run --rcfile=.coveragerc --branch -m pytest", Status.PASS),
            # `--debug` takes a value, as the fuzzing reader already knew (#913).
            ("coverage run --debug trace -m pytest", Status.PASS),
            ("coverage run --source src -m", Status.FAIL),
            ("coverage run tests/run.py", Status.FAIL),
        ):
            with self.subTest(command=command):
                self.assertEqual(self._run({**tests, **github_job("x", command)}).status, status)

    def test_coverage_run_of_no_module_runs_nothing(self) -> None:
        from project_validator.ecosystems.python import COVERAGE_RUN
        from tests.support import command as a_command

        with temp_project({}) as root:
            context = make_context(root)
            self.assertEqual(COVERAGE_RUN.expand(a_command("coverage run -m"), context), [])
            self.assertIsNone(COVERAGE_RUN.expand(a_command("coverage run app.py"), context))

    def test_tox_runs_the_commands_of_its_environments(self) -> None:
        tox = {"tox.ini": "[testenv]\ncommands = pytest\n", "tests/test_app.py": ""}
        self.assertEqual(self._run({**tox, **github_job("x", "tox -e py314")}).status, Status.PASS)

    def test_unittest_test_cases_in_files_of_other_names_are_tests(self) -> None:
        """A `unittest.TestCase` module run as a script counts, whatever its name (microblog, upstream #482)."""
        case = (
            "import unittest\n\nclass UserModelCase(unittest.TestCase):\n"
            "    def test_x(self):\n        self.assertTrue(User())\n"
        )
        for runner in ("python tests.py", "python3 -W error tests.py", "python -m unittest"):
            with self.subTest(runner=runner):
                result = self._run({"tests.py": case, **github_job("x", runner)})
                self.assertEqual(result, Result.passed(f"{UNITTEST_CASES}: 1 file, run by unittest"))
        self.assertEqual(
            self._run({"tests.py": case, **github_job("x", "python tests/helpers.py")}),
            Result.failed(
                f"{UNITTEST_CASES}: 1 file, but no CI configuration runs pytest, unittest or nox", RUN_PYTHON
            ),
        )
        # Run from its folder: the script is found where the step runs (#913).
        moved = {"ci/tests.py": case, **workflow_steps({"run": "python tests.py", "working-directory": "ci"})}
        self.assertEqual(self._run(moved), Result.passed(f"{UNITTEST_CASES}: 1 file, run by unittest"))
        self.assertEqual(self._run({"app.py": "class App(Base):\n    pass\n"}).status, Status.FAIL)
        both = {"tests/test_app.py": case, "tests/base.py": case, **github_job("x", "pytest")}
        self.assertEqual(self._run(both), Result.passed(f"{PYTHON_TESTS} and {UNITTEST_CASES}: 2 files, run by pytest"))

    def test_fails_without_tests(self) -> None:
        result = self._run({"tests/helpers.py": "", "tests/conftest.py": "", **github_job("x", "pytest")})
        self.assertEqual(
            result, Result.failed(f"no tests found ({PYTHON_TESTS})", f"add tests ({PYTHON_TESTS}), and {RUN_PYTHON}")
        )

    def test_fails_when_ci_never_runs_the_tests(self) -> None:
        result = self._run({"tests/test_app.py": "", **github_job("x", "python -m build")})
        self.assertEqual(
            result,
            Result.failed(f"{PYTHON_TESTS}: 1 file, but no CI configuration runs pytest, unittest or nox", RUN_PYTHON),
        )

    def test_unread_ci_makes_whether_tests_run_unknown(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            with self.subTest(ci=provider):
                result = self._run({"tests/test_app.py": "", **ci_running(provider, "make")})
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertEqual(
                    result.message, "whether CI runs the tests is unknown: some of what it runs could not be read"
                )
                self.assertIn(RUN_PYTHON, result.details)


class RustTestsRunTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, tests_run, files, RUST)

    def test_passes_when_tests_exist_and_any_ci_runs_them(self) -> None:
        sources = {
            "src/lib.rs": "#[test]\nfn unit() { assert!(true); }\n",
            "tests/api.rs": "#[tokio::test]\nasync fn api() { assert!(true); }\n",
        }
        for provider in CI_FILES:
            for runner in ("cargo test", "cargo +nightly nextest run", "cargo llvm-cov --branch"):
                with self.subTest(ci=provider, runner=runner):
                    result = self._run({**sources, **ci_running(provider, runner)})
                    expected = Result.passed("#[test] functions: 2 files, run by cargo test")
                    assert_in_ci(self, provider, result, expected)

    def test_fails_without_tests(self) -> None:
        result = self._run({"src/lib.rs": "pub fn testing() { assert!(true); }\n", **github_job("x", "cargo test")})
        hint = "add tests (#[test] functions), and run them in CI with cargo test"
        self.assertEqual(result, Result.failed("no tests found (#[test] functions)", hint))

    def test_fails_when_ci_never_runs_the_tests(self) -> None:
        result = self._run({"src/lib.rs": "#[test]\nfn unit() { assert!(true); }\n", **github_job("x", "cargo build")})
        failed = Result.failed(
            "#[test] functions: 1 file, but no CI configuration runs cargo test", "run them in CI with cargo test"
        )
        self.assertEqual(result, failed)

    def test_wasm_bindgen_tests_run_by_wasm_pack(self) -> None:
        """`#[wasm_bindgen_test]` functions run by `wasm-pack test` through `yarn test` count (ast-grep, #482)."""
        web = (
            '#![cfg(target_arch = "wasm32")]\nuse wasm_bindgen_test::*;\n\n'
            "#[wasm_bindgen_test]\nfn find() { assert!(true); }\n"
        )
        result = self._run(
            {
                "src/lib.rs": "pub fn find() { assert!(true); }\n",
                "tests/web.rs": web,
                **github_job("x", "wasm-pack test --node"),
            }
        )
        self.assertEqual(result, Result.passed("#[test] functions: 1 file, run by cargo test"))

    def test_maturins_action_builds_a_wheel_and_runs_no_tests(self) -> None:
        """PyO3/maturin-action runs `maturin build`, so it hides no tests (ast-grep, #482)."""
        files = {"src/lib.rs": "#[test]\nfn unit() { assert!(true); }\n", **github_job("x", "cargo test")}
        files.update(
            {
                ".github/workflows/wheels.yml": json.dumps(
                    {
                        "jobs": {
                            "linux": {
                                "runs-on": "ubuntu-latest",
                                "steps": [
                                    {
                                        "uses": "PyO3/maturin-action@v1",
                                        "with": {"target": "x86_64", "args": "--release --out dist"},
                                    }
                                ],
                            }
                        }
                    }
                )
            }
        )
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertIn(
            ("maturin", "build", "--release", "--out", "dist"), [command.argv for command in facts.of(Command)]
        )
        self.assertEqual(facts.of(Unknown), ())

    def test_the_release_actions_build_the_crate_or_run_nothing(self) -> None:
        """Release actions hide no tests (ast-grep's release.yml, #482)."""
        jobs = {
            name: {"runs-on": "ubuntu-latest", "steps": [{"uses": uses}]}
            for name, uses in (
                ("crates", "katyo/publish-crates@v2"),
                ("release", "taiki-e/create-gh-release-action@v1"),
                ("assets", "taiki-e/upload-rust-binary-action@v1"),
                ("changelog", "heinrichreimer/action-github-changelog-generator@v2.4"),
            )
        }
        files = {
            "src/lib.rs": "#[test]\nfn unit() { assert!(true); }\n",
            ".github/workflows/release.yml": json.dumps({"jobs": jobs}),
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        argvs = [command.argv for command in facts.of(Command)]
        self.assertEqual(argvs, [("cargo", "publish"), ("cargo", "build", "--release")])
        self.assertEqual(facts.of(Unknown), ())


class AnswerTests(unittest.TestCase):
    def test_a_language_no_known_runner_runs_is_skipped(self) -> None:
        answer = tool_answer(TEST, RUNS, "Lang", Facts(()), ())
        self.assertEqual(
            judge_tests(answer, allow_unknown=False),
            Result(status=Status.SKIP, message="no known test runner runs Lang"),
        )


class MixedLanguageTestsRunTests(unittest.TestCase):
    def test_every_language_needs_tests_and_findings_are_labelled(self) -> None:
        result = run_as(self, tests_run, dict(WELL_CONFIGURED), CXX, PYTHON)
        self.assertEqual(
            result,
            replace(
                Result.failed(
                    f"C++: {CTEST_TESTS}: 2 files, run by ctest; "
                    "Python: no tests found (test_*.py, *_test.py or tests/*_tests.py files)",
                    f"Python: add tests ({PYTHON_TESTS}), and {RUN_PYTHON}",
                ),
            ),
        )
        self.assertEqual(result.histogram, (((), 0.5), (("absent",), 0.5)))  # C++'s lines still fill (#930)


class TestKindsTests(unittest.TestCase):
    def test_the_kinds_several_runners_share_are_said_once(self) -> None:
        """Runners sharing Erlang's test kinds list each kind once."""
        result = run_in_layout(self, "rebar3 Erlang", tests_run, {})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message.count("EUnit tests (*_test() functions)"), 1)
        self.assertEqual(result.message.count("Common Test suites (*_SUITE.erl)"), 1)
        self.assertIn(" or ", result.message)


def _places(files: dict[str, str]) -> dict[str, Result]:
    """Each unit's tests-run result for `files`."""
    with temp_project(files) as root:
        return {place.unit: place.result for place in tests_run.run(make_context(root)).places}


# A Polylith workspace: bricks (components, bases) with tests in test/; a project under projects/ lists the bricks
# it packages and holds no code of its own.
POLYLITH = {
    "workspace.toml": "[tool.polylith]\nnamespace = 'shop'\n",
    "pyproject.toml": "[tool.poetry]\nname = 'shop'\npackages = [\n"
    "  { include = 'shop/cart', from = 'components' },\n  { include = 'shop/cli', from = 'bases' },\n]\n",
    "components/shop/cart/core.py": "def total(xs):\n    return sum(xs)\n",
    "bases/shop/cli/core.py": "from shop.cart import core\n",
    "test/components/shop/cart/test_core.py": "def test_total():\n    assert True\n",
    **github_job("x", "pytest"),
}
POETRY_PROJECT = (
    "[tool.poetry]\nname = 'shop-cli'\npackages = [\n"
    "  { include = 'shop/cart', from = '../../components' },\n  { include = 'shop/cli', from = '../../bases' },\n]\n"
)
HATCH_PROJECT = (
    "[project]\nname = 'shop-api'\n\n[tool.polylith.bricks]\n"
    "'../../components/shop/cart' = 'shop/cart'\n'../../bases/shop/cli' = 'shop/cli'\n"
)


class CodeElsewhereTests(unittest.TestCase):
    """A unit that only references code elsewhere (a Polylith project) is skipped (upstream #482)."""

    def test_a_polylith_project_holds_no_code_to_test(self) -> None:
        files = {
            **POLYLITH,
            "projects/cli/pyproject.toml": POETRY_PROJECT,
            "projects/api/pyproject.toml": HATCH_PROJECT,
        }
        places = _places(files)
        self.assertEqual(places["."].status, Status.PASS)
        for project in ("projects/cli", "projects/api"):
            with self.subTest(project=project):
                self.assertEqual(places[project], Result.skipped("holds no code to test"))

    def test_a_unit_with_code_of_its_own_still_needs_tests(self) -> None:
        own = "[tool.poetry]\nname = 'app'\npackages = [{ include = 'app' }, { include = 'x', from = '../../bases' }]\n"
        files = {
            **POLYLITH,
            "projects/cli/pyproject.toml": POETRY_PROJECT,
            "projects/cli/extra.py": "VALUE = 1\n",
            "projects/app/pyproject.toml": own,
        }
        places = _places(files)
        self.assertEqual(places["projects/cli"].status, Status.FAIL)
        self.assertEqual(places["projects/app"].status, Status.FAIL)


# summoner: its generator's golden outputs are example projects with test suites; CI only builds them and runs
# summoner's own tests.
SUMMONER = {
    "cabal.project": "packages: summoner-cli/\n",
    "summoner-cli/summoner.cabal": "cabal-version: 2.4\nname: summoner\nversion: 0.1\nlibrary\n  exposed-modules: S\n"
    "test-suite summoner-test\n  type: exitcode-stdio-1.0\n  main-is: Spec.hs\n",
    "summoner-cli/src/S.hs": "module S where\n",
    "summoner-cli/test/Spec.hs": "main = pure ()\n",
    "summoner-cli/examples/full/full.cabal": "cabal-version: 2.4\nname: full\nversion: 0.1\n"
    "library\n  exposed-modules: Full\ntest-suite full-test\n  type: exitcode-stdio-1.0\n  main-is: Spec.hs\n",
    "summoner-cli/examples/full/src/Full.hs": "module Full where\n",
    "summoner-cli/examples/full/test/Spec.hs": "main = pure ()\n",
}


CABAL_TESTS = "test-suite sections in .cabal files (or tests: in package.yaml)"
EXAMPLE_SUITE = "summoner-cli/examples/full/full.cabal"


_LIB = "[package]\nname = '{}'\nversion = '0.1.0'\n"
# A crate and a crate of tests whose only test is a fixture (upstream #230).
_FIXTURE_CRATES = {
    "Cargo.toml": "[workspace]\nmembers = ['shop', 'test_suite']\n",
    "shop/Cargo.toml": _LIB.format("shop"),
    "shop/src/lib.rs": "",
    "test_suite/Cargo.toml": _LIB.format("test_suite"),
    "test_suite/fixtures/golden/a.rs": "#[test]\nfn a() { assert!(true); }\n",
}


class FixtureDirectoryTests(unittest.TestCase):
    """The outermost test data folder holding a path (#714: an example's folder is no longer one)."""

    def test_a_file_s_outermost_test_data_folder(self) -> None:
        self.assertEqual(fixture_directory("tests/fixtures/deep/fixtures/x.py"), "tests/fixtures")
        self.assertEqual(fixture_directory("fixtures/x.py"), "fixtures")
        self.assertEqual(fixture_directory("Tests/Fixtures/x.py"), "Tests/Fixtures")

    def test_a_file_named_as_a_folder_is_not_one_but_a_folder_is(self) -> None:
        self.assertIsNone(fixture_directory("tests/fixtures"))
        self.assertEqual(fixture_directory("tests/fixtures", directory=True), "tests/fixtures")

    def test_examples_are_no_test_data(self) -> None:
        self.assertIsNone(fixture_directory("examples/demo/test_demo.py"))


class FixtureTestFilesTests(unittest.TestCase):
    """Examples are product: their tests are tests, run or FAIL as the product's. Tests in test data are data, not
    tests (docs/rules.md section 3, #714)."""

    def test_an_examples_test_suite_is_a_test_suite(self) -> None:
        """The example's suite is its unit's tests, which the whole-suite `cabal test all` selects; not a fixture."""
        ci = github_job("x", "cabal test all", "cd summoner-cli/examples/full && cabal build all")
        places = _places({**SUMMONER, **ci})
        self.assertEqual(places["summoner-cli"], Result.passed(f"{CABAL_TESTS}: 1 file, run by cabal test"))
        self.assertEqual(
            places["summoner-cli/examples/full"], Result.passed(f"{CABAL_TESTS}: 2 files, run by cabal test")
        )

    def test_an_example_whose_tests_no_run_runs_fails(self) -> None:
        """Built but never tested: FAIL, as for the product."""
        ci = github_job("x", "cd summoner-cli/examples/full && cabal build all")
        self.assertEqual(_places({**SUMMONER, **ci})["summoner-cli/examples/full"].status, Status.FAIL)

    def test_an_example_whose_tests_ci_runs_in_its_directory_has_tests(self) -> None:
        ci = github_job("x", "cabal test all", "cd summoner-cli/examples/full && cabal test")
        self.assertEqual(_places({**SUMMONER, **ci})["summoner-cli/examples/full"].status, Status.PASS)

    def test_an_examples_test_files_are_tests_of_the_unit_they_are_in(self) -> None:
        files = {
            "pyproject.toml": "[project]\nname = 'x'\n",
            "x/core.py": "",
            "examples/demo/test_demo.py": "def test_x():\n    assert True\n",
            **github_job("x", "pytest"),
        }
        self.assertEqual(_places(files)["."], Result.passed(f"{PYTHON_TESTS}: 1 file, run by pytest"))

    def test_tests_in_test_data_are_data(self) -> None:
        """`tests/fixtures/` holds data: a test file there is no test, whether CI runs it or not."""
        files = {
            "pyproject.toml": "[project]\nname = 'x'\n",
            "x/core.py": "",
            "data/fixtures/test_bad.py": "def test_x():\n    assert True\n",
            **github_job("x", "pytest"),
        }
        self.assertEqual(
            _places(files)["."],
            Result.failed(f"no tests found ({PYTHON_TESTS})", f"add tests ({PYTHON_TESTS}), and {RUN_PYTHON}"),
        )

    def test_fixtures_ci_runs_in_their_folder_are_tests(self) -> None:
        """A run in the fixture's folder runs it: it is a test, of its unit and of the unit it is lent to."""
        files = {**_FIXTURE_CRATES, **github_job("x", "cd test_suite/fixtures/golden && cargo test")}
        places = _places(files)
        self.assertEqual(places["shop"], Result.passed("#[test] functions: 1 file in test_suite, run by cargo test"))
        self.assertEqual(places["test_suite"], Result.passed("#[test] functions: 1 file, run by cargo test"))

    def test_fixtures_lend_no_tests(self) -> None:
        """A unit of tests lends its tests to the units it tests, but not the fixtures it holds (upstream #230)."""
        files = {**_FIXTURE_CRATES, **github_job("x", "cargo test --workspace")}
        self.assertEqual(_places(files)["shop"].status, Status.FAIL)


# ast-grep's crates/pyo3, cut down: a PyO3 crate built by maturin into ast_grep_py, with no Rust tests; CI runs
# pytest on the wheel, whose tests import the module (#482, #526).
AST_GREP_PYO3 = {
    "Cargo.toml": "[workspace]\nmembers = ['crates/*']\nresolver = '2'\n\n[workspace.package]\nedition = '2024'\n",
    "crates/pyo3/Cargo.toml": (
        '[package]\nname = "ast-grep-py"\nedition.workspace = true\npublish = false\n\n'
        '[lib]\nname = "ast_grep_py"\ncrate-type = ["cdylib"]\n\n'
        '[dependencies]\npyo3 = { version = "0.30.0", optional = true, features = ["anyhow", "py-clone"] }\n\n'
        '[features]\npython = ["pyo3", "pyo3/extension-module"]\n'
    ),
    "crates/pyo3/pyproject.toml": (
        '[build-system]\nrequires = ["maturin>=1.1,<2.0"]\nbuild-backend = "maturin"\n\n'
        '[project]\nname = "ast-grep-py"\n\n[tool.maturin]\nfeatures = ["python"]\n'
    ),
    "crates/pyo3/src/lib.rs": (
        '#![cfg(not(test))]\n#![cfg(feature = "python")]\nuse pyo3::prelude::*;\n\n'
        "/// A Python module implemented in Rust.\n#[pymodule]\n"
        "fn ast_grep_py(m: &Bound<'_, PyModule>) -> PyResult<()> {\n    Ok(())\n}\n"
    ),
    "crates/pyo3/tests/test_simple.py": (
        'from ast_grep_py import SgRoot, Rule\n\nsg = SgRoot("let a = 123", "javascript")\nroot = sg.root()\n\n'
        'def test_is_leaf():\n    node = root.find(pattern="123")\n    assert node.is_leaf()\n'
    ),
    ".github/workflows/pyo3.yml": json.dumps(
        {
            "defaults": {"run": {"working-directory": "./crates/pyo3"}},
            "jobs": {
                "linux": {
                    "runs-on": "ubuntu-22.04",
                    "steps": [
                        {"uses": "actions/checkout@v7"},
                        {
                            "uses": "PyO3/maturin-action@v1",
                            "with": {"args": "--release --out dist", "working-directory": "crates/pyo3"},
                        },
                        {
                            "run": "pip install pytest\n"
                            "pip install --no-index --find-links=dist ast_grep_py --force-reinstall\npytest"
                        },
                    ],
                }
            },
        }
    ),
}
# A pybind11 module `example`, tested only by Python tests that import it, run by CI once the module is built.
PYBIND11_EXAMPLE = {
    "CMakeLists.txt": (
        "cmake_minimum_required(VERSION 3.15)\nproject(example LANGUAGES CXX)\n"
        "find_package(pybind11 CONFIG REQUIRED)\npybind11_add_module(example src/example.cpp)\n"
    ),
    "src/example.cpp": (
        "#include <pybind11/pybind11.h>\n\nint add(int i, int j) { return i + j; }\n\n"
        'PYBIND11_MODULE(example, m) { m.def("add", &add); }\n'
    ),
    "pyproject.toml": (
        '[build-system]\nrequires = ["scikit-build-core", "pybind11"]\nbuild-backend = "scikit_build_core.build"\n'
    ),
    "tests/test_example.py": "import example\n\n\ndef test_add():\n    assert example.add(1, 2) == 3\n",
    **github_job("ubuntu-latest", "pip install .", "pytest tests"),
}


class CrossLanguageTestsTests(unittest.TestCase):
    """A native module is tested by another language's tests that import it (#526)."""

    def _result(self, files: dict[str, str], unit: str, ecosystem: str) -> Result:
        with temp_project(files) as root:
            places = tests_run.run(make_context(root)).places
        return next(place.result for place in places if place.unit == unit and place.ecosystem == ecosystem)

    def test_a_pyo3_crate_is_tested_by_the_python_tests_that_import_its_module(self) -> None:
        result = self._result(AST_GREP_PYO3, "crates/pyo3", "Rust")
        self.assertEqual(result, Result.passed(f"{PYTHON_TESTS} through ast_grep_py: 1 file, run by pytest"))

    def test_a_crate_without_a_library_name_builds_the_module_its_package_names(self) -> None:
        """Cargo names a library after its package, `-` as `_`."""
        manifest = AST_GREP_PYO3["crates/pyo3/Cargo.toml"].replace('name = "ast_grep_py"\n', "")
        result = self._result({**AST_GREP_PYO3, "crates/pyo3/Cargo.toml": manifest}, "crates/pyo3", "Rust")
        self.assertEqual(result, Result.passed(f"{PYTHON_TESTS} through ast_grep_py: 1 file, run by pytest"))

    def test_python_tests_that_do_not_import_the_module_test_nothing_of_it(self) -> None:
        files = {
            **AST_GREP_PYO3,
            "crates/pyo3/tests/test_simple.py": "import json\n\n\ndef test_x():\n    assert json\n",
        }
        self.assertEqual(self._result(files, "crates/pyo3", "Rust").status, Status.FAIL)

    def test_a_pybind11_module_is_tested_by_the_python_tests_that_import_it(self) -> None:
        result = self._result(PYBIND11_EXAMPLE, ".", "C++")
        self.assertEqual(result, Result.passed(f"{PYTHON_TESTS} through example: 1 file, run by pytest"))

    def test_each_module_the_tests_import_is_named(self) -> None:
        files = {
            **PYBIND11_EXAMPLE,
            "CMakeLists.txt": PYBIND11_EXAMPLE["CMakeLists.txt"] + "pybind11_add_module(other src/other.cpp)\n",
            "src/other.cpp": PYBIND11_EXAMPLE["src/example.cpp"].replace("example", "other"),
            "tests/test_example.py": "import example\nimport other\n\n\ndef test_both():\n    assert example, other\n",
        }
        result = self._result(files, ".", "C++")
        self.assertEqual(result, Result.passed(f"{PYTHON_TESTS} through example, other: 1 file, run by pytest"))

    def test_a_module_whose_name_is_not_read_passes_on_the_host_s_tests(self) -> None:
        """Code the Python build compiles passes when the Python tests run, whatever the module's name."""
        cmake = PYBIND11_EXAMPLE["CMakeLists.txt"].replace("pybind11_add_module(example", "pybind11_add_module(${NAME}")
        result = self._result({**PYBIND11_EXAMPLE, "CMakeLists.txt": cmake}, ".", "C++")
        self.assertEqual(
            result, Result.passed("built into the Python package (Python packaging), which pytest exercises")
        )
        with temp_project({**PYBIND11_EXAMPLE, "CMakeLists.txt": cmake}) as root:
            [answer] = _answers("C++", make_context(root).facts).units
        expected = {"language": "C++", "unit": ".", "host": "Python packaging", "by": ["pytest"]}
        self.assertEqual(answer.as_dict(), expected)

    def test_whether_the_host_s_tests_run_unknown_leaves_the_module_s_unknown(self) -> None:
        files = {**PYBIND11_EXAMPLE, **github_job("ubuntu-latest", "pip install .", "./ci/test.sh")}
        # Also when the module's name is not read, so the code has no tests of its own: the host's answer holds.
        cmake = PYBIND11_EXAMPLE["CMakeLists.txt"].replace("pybind11_add_module(example", "pybind11_add_module(${NAME}")
        for found in (files, {**files, "CMakeLists.txt": cmake}):
            with self.subTest(cmake=found["CMakeLists.txt"]):
                result = self._result(found, ".", "C++")
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertTrue(result.message.startswith("whether CI runs the tests is unknown"), result.message)


class RunHintTests(unittest.TestCase):
    def test_with_no_known_runner_the_hint_names_none(self) -> None:
        answer = ToolAnswer(
            aspect=TEST, language="Lang", level=RUNS, answer=Answer.NO, defined=(("runner", ("t.lang",)),)
        )
        self.assertEqual(
            judge_tests(answer, allow_unknown=False),
            Result.failed("tests: 1 file, but no CI configuration runs ", "run them in CI"),
        )


class PythonRunsTests(unittest.TestCase):
    """The script or module a Python interpreter runs, and what follows it (#913)."""

    def test_the_interpreter_s_own_options_are_skipped(self) -> None:
        from project_validator.ecosystems.python import coverage_runs, python_runs

        cases = {
            ("python", "-c", "x", "t.py"): ("-c", "x", "t.py"),
            ("python", "-W", "error", "t.py"): ("t.py",),
            ("python", "-u", "t.py"): ("t.py",),
            ("python", "-u"): (),
            ("python", "-m", "pytest"): ("-m", "pytest"),
            ("python", "-", "t.py"): ("-", "t.py"),
        }
        self.assertEqual({argv: python_runs(argv) for argv in cases}, cases)
        self.assertEqual(coverage_runs(("coverage", "run", "--branch")), ())
        self.assertEqual(coverage_runs(("coverage", "run", "--debug", "trace", "t.py")), ("t.py",))
