from __future__ import annotations

import json
import re
import unittest

from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.python import _for_all, _for_some
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    OUTSIDE_TRIGGER,
    WELL_CONFIGURED,
    c_family_layouts_built_with,
    ci_running,
    github_job,
    make_context,
    run_in_every_layout,
    temp_project,
)

SEARCHED = "warnings are not treated as errors in CI configuration or the build files"
MSVC_AND_GCC = {
    ".github/workflows/ci.yml": json.dumps(
        {
            "jobs": {
                "linux": {"runs-on": "ubuntu-latest", "steps": [{"run": "cmake -S . -B build"}]},
                "windows": {"runs-on": "windows-latest", "steps": [{"run": "cmake -S . -B build"}]},
            }
        }
    )
}


class WarningsAsErrorsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(
            self, warnings_as_errors, files, c_family_layouts_built_with(warnings_as_errors, "CMake")
        )

    # Languages with a warnings-as-errors switch: C/C++ (-Werror, /WX), JVM, .NET, JavaScript (eslint
    # --max-warnings 0) and PHP (PHPUnit failOn*). Other languages are judged by compiler-warnings.
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertLessEqual(C_FAMILY | {"JavaScript", "Java", "Python"}, warnings_as_errors.languages)

    def test_fails_without_warnings_as_errors(self) -> None:
        result = self._run(BARE_PROJECT)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("warnings are not treated as errors", result.message)
        self.assertIn("CMAKE_COMPILE_WARNING_AS_ERROR", result.details[0])
        self.assertEqual(
            result.message,
            SEARCHED,
        )

    def test_w_leaves_no_warning_to_treat_as_an_error(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(-Werror)\nadd_compile_options(-w)\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_werror_behind_an_option_no_ci_build_sets_is_named(self) -> None:
        """Upstream #772: the result says what is there and the definition that would build it."""
        behind = {"CMakeLists.txt": 'option(WERROR "" OFF)\nif(WERROR)\n  add_compile_options(-Werror)\nendif()\n'}
        result = self._run(behind)
        self.assertEqual((result.status, result.message), (Status.FAIL, SEARCHED))
        self.assertEqual(
            result.details[1:],
            ("-Werror is set in CMakeLists.txt only with -DWERROR=ON, which no CI build is configured with",),
        )
        built = self._run({**behind, **github_job("ubuntu-latest", "cmake -B b -DWERROR=ON")})
        self.assertEqual(built, Result.passed("warnings are treated as errors with -Werror"))

    def test_passes_with_werror_in_an_optional_configuration(self) -> None:
        result = self._run(WELL_CONFIGURED)
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.message, "warnings are treated as errors with -Werror")

    def test_passes_with_msvc_wx_when_ci_builds_with_msvc(self) -> None:
        msvc = {"CMakeLists.txt": "if(MSVC)\n  add_compile_options(/W4 /WX)\nendif()\n"}
        result = self._run({**msvc, **github_job("windows-latest", "cmake -S . -B build")})
        self.assertEqual(result, Result.passed("warnings are treated as errors with /WX"))
        self.assertEqual(self._run(msvc).status, Status.FAIL)

    def test_passes_with_the_cmake_variable(self) -> None:
        result = self._run({"CMakeLists.txt": "set(CMAKE_COMPILE_WARNING_AS_ERROR ON)\n"})
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.message, "warnings are treated as errors with -Werror")

    def test_passes_with_the_target_property(self) -> None:
        result = self._run({"CMakeLists.txt": "set_target_properties(app PROPERTIES COMPILE_WARNING_AS_ERROR TRUE)\n"})
        self.assertEqual(result.status, Status.PASS)

    def test_passes_with_the_cmake_variable_set_from_any_ci(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                configure = ci_running(provider, "cmake -S . -B build -DCMAKE_COMPILE_WARNING_AS_ERROR:BOOL=ON")
                result = self._run(configure)
                if provider in OUTSIDE_TRIGGER:
                    self.assertEqual(result.status, Status.UNKNOWN, result)
                else:
                    self.assertEqual(result, Result.passed("warnings are treated as errors with -Werror"))

    def test_passes_with_werror_in_any_ci(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "cmake -S . -B build -DCMAKE_CXX_FLAGS=-Werror"))
                if provider in OUTSIDE_TRIGGER:
                    self.assertEqual(result.status, Status.UNKNOWN, result)
                else:
                    self.assertEqual(result.status, Status.PASS)
                    self.assertEqual(result.message, "warnings are treated as errors with -Werror")

    def test_werror_given_to_a_formatter_or_analyzer_is_not_the_compilers(self) -> None:
        """#958: a flag on a tool's own command line is that tool's; the build a launcher runs is the compiler's."""
        files = {
            "CMakeLists.txt": "project(app C)\nadd_executable(app main.c)\n",
            "main.c": "int main(void) { return 0; }\n",
            ".clang-format": "BasedOnStyle: LLVM\n",
        }
        for step, treated in (
            ("clang-format --dry-run -Werror main.c", False),
            ("clang-tidy main.c -- -Werror", False),
            ("scan-build make CFLAGS=-Werror", True),
            ("gcc -Werror -c main.c", True),
            # A test run builds.
            ("make check CFLAGS=-Werror", True),
            ("bazel test --copt=-Werror //...", True),
            # A build that runs an analyzer is the compiler's.
            ("cmake -B build -DCMAKE_C_FLAGS=-Werror -DCMAKE_C_CLANG_TIDY=clang-tidy", True),
            ("clang-format-18 --dry-run -Werror main.c", False),
            # One step: each command is judged on its own.
            ("gcc -Werror -c main.c && clang-format --dry-run -Werror main.c", True),
            ("gcc -c main.c\nclang-format --dry-run -Werror main.c", False),
            ("shellcheck -Werror build.sh", False),
        ):
            with self.subTest(step=step), temp_project({**files, **github_job("ubuntu-latest", step)}) as root:
                result = warnings_as_errors.run(make_context(root))
                self.assertEqual("C: warnings are treated as errors with -Werror" in result.message, treated, result)

    def test_passes_with_the_cmake_variable_in_a_preset(self) -> None:
        for value in ('"ON"', "true", '{"type": "BOOL", "value": "ON"}'):
            with self.subTest(value=value):
                variables = f'{{"CMAKE_COMPILE_WARNING_AS_ERROR": {value}}}'
                preset = f'{{"configurePresets": [{{"name": "ci", "cacheVariables": {variables}}}]}}'
                result = self._run({"CMakePresets.json": preset})
                self.assertEqual(result.status, Status.PASS)

    def test_reports_every_form_found(self) -> None:
        result = self._run({"CMakeLists.txt": "add_compile_options(-Werror /WX)\n", **MSVC_AND_GCC})
        self.assertEqual(result.message, "warnings are treated as errors with -Werror, /WX")

    def test_disabled_or_partial_settings_do_not_count(self) -> None:
        result = self._run(
            {
                "CMakeLists.txt": """\
                    set(CMAKE_COMPILE_WARNING_AS_ERROR OFF)
                    add_compile_options(-Werror=return-type -Wno-error /WX:NO)
                    """,
                "CMakePresets.json": """\
                    {"configurePresets": [{"name": "ci", "cacheVariables": {"CMAKE_COMPILE_WARNING_AS_ERROR": false}}]}
                    """,
            }
        )
        self.assertEqual(result.status, Status.FAIL)

    def test_commented_out_werror_does_not_count(self) -> None:
        result = self._run({"CMakeLists.txt": "# add_compile_options(-Werror)\n"})
        self.assertEqual(result.status, Status.FAIL)


class MesonWarningsAsErrorsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        layouts = c_family_layouts_built_with(warnings_as_errors, "Meson")
        self.assertTrue(layouts)
        return run_in_every_layout(self, warnings_as_errors, files, layouts)

    def test_fails_without_werror(self) -> None:
        result = self._run({})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            SEARCHED,
        )
        self.assertIn("werror=true", result.details[0])

    def test_passes_with_the_werror_option(self) -> None:
        cases = {
            "meson.build": "project('app', 'cpp', default_options: ['warning_level=3', 'werror=true'])\n",
        }
        for path, text in {**cases, **github_job("ubuntu-latest", "meson setup build -Dwerror=true")}.items():
            with self.subTest(path=path):
                result = self._run({path: text})
                self.assertEqual(result, Result.passed("warnings are treated as errors with -Werror"))

    def test_passes_with_werror_or_wx_as_project_arguments(self) -> None:
        result = self._run({"meson.build": "add_project_arguments('-Werror', language: ['c', 'cpp'])\n"})
        self.assertEqual(result.message, "warnings are treated as errors with -Werror")

    def test_disabled_or_commented_out_werror_and_cmake_settings_do_not_count(self) -> None:
        result = self._run(
            {
                "meson.build": "project('app', 'cpp', default_options: ['werror=false'])\n# werror=true\n",
                "CMakePresets.json": '{"cacheVariables": {"CMAKE_COMPILE_WARNING_AS_ERROR": "ON"}}',
            }
        )
        self.assertEqual(result.status, Status.FAIL)


class PythonWarningsAsErrorsTests(unittest.TestCase):
    """Python's warnings made errors (`-W error`, PYTHONWARNINGS, pytest's filterwarnings) are its warnings-as-errors
    (docs/rules.md section 2)."""

    def _run(self, files: dict[str, str]) -> Result:
        with temp_project({"pyproject.toml": "[project]\nname = 'app'\n", "app.py": "", **files}) as root:
            return warnings_as_errors.run(make_context(root))

    def test_any_spelling_passes(self) -> None:
        for files in (
            github_job("ubuntu-latest", "python -W error -m pytest"),
            {**github_job("ubuntu-latest", "pytest"), "pytest.ini": "[pytest]\nfilterwarnings = error\n"},
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(files).status, Status.PASS)

    def test_fails_without_one(self) -> None:
        result = self._run(github_job("ubuntu-latest", "python -m pytest"))
        self.assertEqual(result.status, Status.FAIL)

    def test_all_warnings_in_every_spelling_pass(self) -> None:
        """`error` anywhere a later bare action does not override (#872)."""
        cases = (
            github_job("ubuntu-latest", "python -Werror -m pytest"),
            github_job("ubuntu-latest", "pytest --pythonwarnings error"),
            github_job("ubuntu-latest", "PYTHONWARNINGS=error python -m unittest"),
            {
                **github_job("ubuntu-latest", "pytest"),
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-W error"\n',
            },
            {**github_job("ubuntu-latest", "pytest"), "pytest.ini": "[pytest]\naddopts = -q -W error\n"},
            {
                **github_job("ubuntu-latest", "pytest"),
                "pyproject.toml": "[tool.pytest.ini_options]\n"
                'filterwarnings = [\n  "ignore::UserWarning",\n  "error",\n]\n',
            },
            {
                **github_job("ubuntu-latest", "pytest"),
                "pytest.ini": "[pytest]\nfilterwarnings =\n    ignore::UserWarning\n    error\n",
            },
            {
                **github_job("ubuntu-latest", "pytest"),
                "pytest.ini": "[pytest]\nfilterwarnings =\n    error\n    ignore::UserWarning\n",
            },
        )
        self.assertEqual([self._run(files).status for files in cases], [Status.PASS] * len(cases))

    def test_one_category_is_the_core(self) -> None:
        cases = (
            github_job("ubuntu-latest", "python -W error::DeprecationWarning -m pytest"),
            github_job("ubuntu-latest", "PYTHONWARNINGS=error::DeprecationWarning pytest"),
            {
                **github_job("ubuntu-latest", "pytest"),
                "pyproject.toml": '[tool.pytest.ini_options]\nfilterwarnings = ["error::DeprecationWarning"]\n',
            },
            {
                **github_job("ubuntu-latest", "pytest"),
                "pytest.ini": "[pytest]\nfilterwarnings =\n    error::DeprecationWarning\n",
            },
        )
        warned = Result.warned(
            "only the core of warnings as errors: errors fail CI with one category of warnings as errors, not every "
            "warning",
            'run the code with -W error (or filterwarnings = ["error"] in the pytest settings)',
            cause="core-only",
        )
        self.assertEqual([self._run(files) for files in cases], [warned] * len(cases))

    def test_error_overridden_later_is_none(self) -> None:
        cases = (
            github_job("ubuntu-latest", "python -W error -W default -m pytest"),
            {
                **github_job("ubuntu-latest", "pytest"),
                "pytest.ini": "[pytest]\nfilterwarnings =\n    error\n    ignore\n",
            },
            {
                **github_job("ubuntu-latest", "pytest"),
                "pyproject.toml": '[tool.pytest.ini_options]\nfilterwarnings = ["error", "default"]\n',
            },
            github_job("ubuntu-latest", "cmake -DCMAKE_CXX_FLAGS=-Werror && pytest"),
        )
        self.assertEqual([self._run(files).status for files in cases], [Status.FAIL] * len(cases))


class PythonWarningFilterTests(unittest.TestCase):
    """The filters built for all warnings and for some (#872), searched directly."""

    def test_a_filter_for_all_is_the_last_such_given(self) -> None:
        texts = (
            "pytest -W error",
            "python -Werror -m pytest",
            "PYTHONWARNINGS=error pytest",
            'addopts = "-W error"',
            '[tool.pytest.ini_options]\nfilterwarnings = ["ignore::UserWarning", "error"]',
            "[pytest]\nfilterwarnings =\n    ignore::UserWarning\n    error\n",
            "pytest -W error -W ignore",
            "pytest -W error::DeprecationWarning",
            'filterwarnings = ["error", "ignore"]',
            "[pytest]\nfilterwarnings =\n    error\n    default\n",
            "cmake -DCMAKE_CXX_FLAGS=-Werror",
        )
        pattern = re.compile(_for_all("error"), re.MULTILINE)
        found = [bool(pattern.search(text)) for text in texts]
        self.assertEqual(found, [True] * 6 + [False] * 5)

    def test_a_filter_for_some_names_what_it_filters(self) -> None:
        texts = (
            "pytest -W error::DeprecationWarning",
            "PYTHONWARNINGS=error:some message",
            'filterwarnings = ["error::DeprecationWarning"]',
            "[pytest]\nfilterwarnings =\n    error::DeprecationWarning\n",
            "pytest -W error",
            "pytest -W error::",
            'filterwarnings = ["error"]',
            "[pytest]\nfilterwarnings =\n    error\n",
        )
        pattern = re.compile(_for_some("error"), re.MULTILINE)
        found = [bool(pattern.search(text)) for text in texts]
        self.assertEqual(found, [True] * 4 + [False] * 4)

    def test_the_action_is_the_one_asked_for(self) -> None:
        texts = ("pytest -W ignore", "pytest -W error", "pytest -W ignore::UserWarning", "pytest -W error::UserWarning")
        found = [[bool(re.search(build("ignore"), text)) for text in texts] for build in (_for_all, _for_some)]
        self.assertEqual(found, [[True, False, False, False], [False, False, True, False]])
