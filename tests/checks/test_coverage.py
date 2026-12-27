from __future__ import annotations

import unittest

from project_validator.checks.coverage import coverage
from project_validator.core import Options, Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Command
from project_validator.facts.coverage import Granularity
from project_validator.facts.tools import ToolRun
from project_validator.policy import unknown
from project_validator.policy.coverage import judge_coverage
from project_validator.questions import Answer
from project_validator.questions.coverage import CoverageAnswer, GranularityAnswer, language_coverage
from tests.support import (
    CI_FILES,
    GITHUB_WORKFLOW,
    OUTSIDE_TRIGGER,
    PUSH_TO_MAIN,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    WELL_CONFIGURED_PYTHON,
    WELL_CONFIGURED_RUST,
    assert_in_ci,
    ci_running,
    github_job,
    make_context,
    run_as,
    run_in_every_layout,
    temp_project,
)

ALLOW_UNKNOWN = Options(allow_unknown=True)


REPORT_HINT = "consider reporting branch coverage where it can be seen (a report CI publishes, a coverage service)"


def _gate_hint(threshold: str) -> str:
    """The hint naming the threshold of the tool that measures (upstream #741)."""
    return f"fail CI when branch coverage falls below a threshold ({threshold}, a Codecov status target)"


LATE = "pytest-cov runs only after merge"
CODECOV_TARGET = {"codecov.yml": "coverage:\n  status:\n    project:\n      default:\n        target: 90%\n"}
C_PATH_HINT = (
    "consider adding path coverage (e.g. lcov --mcdc-coverage, gcov --conditions, llvm-cov show -show-mcdc, "
    "gcc -fcondition-coverage, gcc -fpath-coverage, clang -fcoverage-mcdc)"
)


class CoverageTests(unittest.TestCase):
    def _run(self, files: dict[str, str], options: Options | None = None) -> Result:
        return run_in_every_layout(self, coverage, files, options=options)

    def test_declares_the_languages_it_judges(self) -> None:
        # Coverage tools add languages, so only the stable ones are pinned.
        self.assertLessEqual(C_FAMILY | {"Python", "Rust"}, coverage.languages)

    def test_fails_without_branch_coverage_and_says_what_is_reported(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "gcovr --txt-metric line"), ALLOW_UNKNOWN)
                self.assertEqual(result.status, Status.FAIL)
                if provider not in OUTSIDE_TRIGGER:
                    self.assertIn("line coverage is reported with gcovr", result.details)

    def test_what_ci_configuration_that_is_not_parsed_hides_is_an_error_unless_allowed(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "gcovr"))
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertEqual(
                    result.message,
                    "whether CI measures branch coverage is unknown: some of what it runs could not be read",
                )
                self.assertTrue(result.details[0].startswith("not read: the jobs and commands:"), result.details)
                self.assertEqual(result.details[-1], "pass --allow-unknown to judge only what could be read")
                allowed = self._run(ci_running(provider, "gcovr"), ALLOW_UNKNOWN)
                # Only what is known to run before merge is judged: an outside trigger's run is not.
                measured = "coverage is measured, but not branch coverage, and no threshold fails CI"
                unmeasured = "no branch coverage measurement found in what CI runs"
                self.assertEqual(allowed.message, unmeasured if provider in OUTSIDE_TRIGGER else measured)
                self.assertEqual(allowed.causes, () if provider in OUTSIDE_TRIGGER else ("report-only",))

    def test_branch_coverage_without_path_coverage_suggests_it(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(
                    ci_running(provider, "lcov --rc branch_coverage=1 --capture --fail-under-branches 80")
                )
                assert_in_ci(self, provider, result, Result.passed("branch coverage is gated with lcov", C_PATH_HINT))

    def test_path_coverage_is_reported_as_a_bonus(self) -> None:
        result = self._run(WELL_CONFIGURED)
        self.assertEqual(
            result.message,
            "branch coverage is gated with gcovr; path coverage bonus: measured with gcc -fcondition-coverage "
            "(not reported)",
        )

    def test_measured_reported_and_gated_are_told_apart(self) -> None:
        """Measured (counters collected) < reported (numbers shown) < gated (CI fails under a threshold) (#170).
        Only gated passes: measured or reported alone is report-only (upstream #453)."""
        lcov = _gate_hint("lcov --fail-under-branches")
        ungated = {
            "lcov --rc branch_coverage=1 --capture -o cov.info": ("measured with lcov", (REPORT_HINT, lcov)),
            "genhtml --branch-coverage cov.info": ("reported with lcov", (lcov,)),
            "gcovr --xml x": ("reported with gcovr", (_gate_hint("gcovr --fail-under-branch"),)),
        }
        for line, (reached, hints) in ungated.items():
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                expected = Result.failed(
                    f"branch coverage is {reached}, but no threshold fails CI when it falls",
                    *hints,
                    cause="report-only",
                )
                self.assertEqual(result, expected)
        for line, tool in (
            ("lcov --list cov.info --rc branch_coverage=1 --fail-under-branches 80", "lcov"),
            ("gcovr --xml x --fail-under-branch 90", "gcovr"),
        ):
            with self.subTest(line=line):
                expected = Result.passed(f"branch coverage is gated with {tool}", C_PATH_HINT)
                self.assertEqual(self._run(github_job("ubuntu-latest", line)), expected)

    def test_gated_lines_warn_and_genhtml_reports_branches_only_when_asked(self) -> None:
        # Enforced line coverage where branch coverage is possible.
        line_gated = self._run(github_job("ubuntu-latest", "gcovr --xml x --fail-under-line 90"))
        self.assertEqual(
            line_gated,
            Result.warned(
                "branch coverage is reported with gcovr; line coverage is enforced, but no branch threshold",
                "fail CI when branch coverage falls below a threshold (gcovr --fail-under-branch, a Codecov status "
                "target)",
                cause="line-coverage",
            ),
        )
        enforced = self._run(github_job("ubuntu-latest", "gcovr -r . --fail-under-line 90"))
        self.assertEqual(
            (enforced.status, enforced.message), (Status.WARN, "coverage is enforced, but not branch coverage")
        )
        self.assertEqual(
            enforced.details,
            (
                "line coverage is gated with gcovr",
                "consider measuring branch coverage in CI: gcovr --xml, lcov --rc branch_coverage=1, gcov "
                "--branch-counts, llvm-cov report",
            ),
        )
        capture = "lcov --rc branch_coverage=1 --capture -o c.info"
        both = github_job("ubuntu-latest", capture, "genhtml --branch-coverage c.info")
        self.assertEqual(self._run(both).message.split(",")[0], "branch coverage is reported with lcov")
        # genhtml shows branches only when asked to.
        lines_only = github_job("ubuntu-latest", capture, "genhtml c.info")
        self.assertEqual(self._run(lines_only).message.split(",")[0], "branch coverage is measured with lcov")

    def test_the_path_coverage_bonus_says_its_rung(self) -> None:
        cases = {
            "gcovr --xml x --fail-under-branch 90": "measured with gcc -fcondition-coverage (not reported)",
            "gcovr --xml x --fail-under-branch 90 --fail-under-decision 50": "gated with gcovr",
            "gcovr --xml x --fail-under-branch 90 && llvm-cov show ./t -show-mcdc": "reported with llvm-cov",
        }
        for line, bonus in cases.items():
            with self.subTest(line=line):
                files = github_job("ubuntu-latest", "cmake -S . -B b -DCMAKE_CXX_FLAGS=-fcondition-coverage", line)
                self.assertEqual(
                    self._run(files).message, f"branch coverage is gated with gcovr; path coverage bonus: {bonus}"
                )

    def test_no_threshold_beside_a_command_not_read_is_unknown(self) -> None:
        """The command may hold the threshold (docs/rules.md section 1, rule 2)."""
        files = github_job("ubuntu-latest", "gcovr --xml x && ${{ inputs.gate }}")
        result = self._run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        asks = "branch coverage is reported with gcovr, but whether a branch threshold fails CI is unknown"
        self.assertTrue(result.message.startswith(asks))
        self.assertEqual(self._run(files, Options(allow_unknown=True)).status, Status.FAIL)

    def test_every_gcovr_report_but_the_default_text_counts_branches(self) -> None:
        branch = "branch coverage is reported with gcovr, but no threshold fails CI when it falls"
        for options in ("--xml coverage.xml", "--html-details out.html", "--txt-metric branch", "-b", "--sonarqube x"):
            with self.subTest(options=options):
                self.assertEqual(self._run(github_job("ubuntu-latest", f"gcovr {options}")).message, branch)
        line = "coverage is measured, but not branch coverage, and no threshold fails CI"
        self.assertEqual(self._run(github_job("ubuntu-latest", "gcovr -r .")).message, line)
        configured = {"gcovr.cfg": "# reports\nxml = coverage.xml\n", **github_job("ubuntu-latest", "gcovr")}
        self.assertEqual(self._run(configured).message, branch)

    def test_lcov_reads_the_configuration_file_it_names_or_the_lcovrc_beside_it(self) -> None:
        rc = "# counters\nbranch_coverage = 1\n"
        cases = {
            ".lcovrc": (".lcovrc", "lcov --capture -o c.info"),
            "--config-file": ("ci/lcov.rc", "lcov --config-file ci/lcov.rc --capture -o c.info"),
        }
        for name, (path, line) in cases.items():
            with self.subTest(configuration=name):
                files = {path: rc, **github_job("ubuntu-latest", line)}
                self.assertEqual(
                    self._run(files).message,
                    "branch coverage is measured with lcov, but no threshold fails CI when it falls",
                )
        unconfigured = self._run(github_job("ubuntu-latest", "lcov --capture -o c.info"), ALLOW_UNKNOWN)
        self.assertEqual(unconfigured.status, Status.FAIL)

    def test_opencppcoverage_reports_lines_of_the_tests_it_runs(self) -> None:
        """OpenCppCoverage reports line coverage of the tests run after `--` (cmake_template, upstream #282)."""
        line = "OpenCppCoverage.exe --export_type cobertura:coverage.xml --cover_children -- ctest -C Debug"
        result = self._run(github_job("windows-latest", line), ALLOW_UNKNOWN)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("line coverage is reported with OpenCppCoverage", result.details)
        with temp_project(github_job("windows-latest", line)) as root:
            commands = [command.argv for command in make_context(root).facts.of(Command)]
        self.assertIn(("ctest", "-C", "Debug"), commands)

    def test_gcov_and_llvm_cov(self) -> None:
        """Each gated by a Codecov target on its upload."""
        for line, expected in (
            ("gcov -b main.gcda", "branch coverage is gated with gcov"),
            ("x86_64-linux-gnu-gcov-14 --branch-counts main.gcda", "branch coverage is gated with gcov"),
            ("llvm-cov gcov -bc main.gcda", "branch coverage is gated with llvm-cov"),
            ("llvm-cov-18 report ./test -instr-profile=x.profdata", "branch coverage is gated with llvm-cov"),
            (
                "llvm-cov show ./test -show-branches=count -show-mcdc",
                "branch coverage is gated with llvm-cov; path coverage bonus: gated with llvm-cov",
            ),
            (
                "gcov -b --conditions main.gcda",
                "branch coverage is gated with gcov; path coverage bonus: gated with gcov",
            ),
        ):
            with self.subTest(line=line):
                files = {**CODECOV_TARGET, **github_job("ubuntu-latest", line, "codecov")}
                self.assertEqual(self._run(files).message, expected)
        for line in (
            "gcov main.gcda",
            "llvm-cov show ./test",
            "llvm-cov export ./test -show-branch-summary=false",
            "llvm-cov --version",
        ):
            with self.subTest(line=line):
                self.assertEqual(self._run(github_job("ubuntu-latest", line)).status, Status.FAIL)

    def test_path_coverage_instrumentation_on_the_command_line_or_in_the_cmake_files_configured(self) -> None:
        gate = "gcovr --xml x --fail-under-branch 90"
        flags = github_job("ubuntu-latest", "cmake -S . -B b -DCMAKE_CXX_FLAGS='-fcoverage-mcdc'", gate)
        self.assertEqual(
            self._run(flags).message,
            "branch coverage is gated with gcovr; path coverage bonus: measured with clang -fcoverage-mcdc "
            "(not reported)",
        )
        cmake = {"CMakeLists.txt": "add_compile_options(-fpath-coverage)\n"}
        configured = self._run({**cmake, **github_job("ubuntu-latest", "cmake -S . -B b", gate)})
        self.assertEqual(
            configured.message,
            "branch coverage is gated with gcovr; path coverage bonus: measured with gcc -fpath-coverage "
            "(not reported)",
        )
        # Building does not read the CMake files, and a comment sets nothing.
        commented = {"CMakeLists.txt": "# add_compile_options(-fpath-coverage)\n"}
        for files in (
            {**cmake, **github_job("ubuntu-latest", "cmake --build b", gate)},
            {**commented, **github_job("ubuntu-latest", "cmake -S . -B b", gate)},
        ):
            with self.subTest(files=files):
                expected = Result.passed("branch coverage is gated with gcovr", C_PATH_HINT)
                self.assertEqual(self._run(files), expected)

    def test_launchers_run_the_tool(self) -> None:
        for line in ("uvx gcovr", "pipx run --spec gcovr gcovr", "python3 -m gcovr"):
            with self.subTest(line=line):
                gated = github_job("ubuntu-latest", f"{line} --xml x --fail-under-branch 90")
                self.assertEqual(self._run(gated).status, Status.PASS)
        self.assertEqual(self._run(github_job("ubuntu-latest", "npx --yes", "uvx --from gcovr")).status, Status.FAIL)

    def test_python_branch_coverage_does_not_count_for_c_and_cxx(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "coverage run --branch -m pytest --cov-branch"), ALLOW_UNKNOWN)
                self.assertEqual(result.status, Status.FAIL)


class PythonCoverageTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, coverage, files, PYTHON)

    def test_coverage_py_branch_gate_in_any_ci_passes_without_a_path_coverage_hint(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                commands = ("python -m coverage run --branch -m pytest", "python -m coverage report --fail-under=90")
                result = self._run(ci_running(provider, *commands))
                assert_in_ci(self, provider, result, Result.passed("branch coverage is gated with coverage.py"))

    def test_every_coverage_py_report_gates_the_branches_its_job_s_coverage_run_measured(self) -> None:
        """Each report command gates with `--fail-under`; a `--branch` on another command measures no branches."""
        for report in ("report", "xml", "json", "html", "lcov"):
            with self.subTest(report=report):
                found = self._run(
                    github_job("ubuntu-latest", "coverage run --branch -m pytest", f"coverage {report} --fail-under=90")
                )
                self.assertEqual(found, Result.passed("branch coverage is gated with coverage.py"))
        lines = self._run(
            github_job(
                "ubuntu-latest", "coverage run -m pytest", "./ci --branch main", "coverage report --fail-under=90"
            )
        )
        self.assertEqual(lines.message, "coverage is enforced, but not branch coverage")

    def test_coverage_py_reports_what_the_job_measured_and_gates_with_fail_under(self) -> None:
        """`coverage run` measures; `coverage report`/`xml`/`json`/`html` reports; `fail_under` gates."""
        run = "coverage run --branch -m pytest"
        reported = Result.failed(
            "branch coverage is reported with coverage.py, but no threshold fails CI when it falls",
            _gate_hint("coverage.py fail_under"),
            cause="report-only",
        )
        for report in ("coverage report", "coverage xml -o cov.xml"):
            with self.subTest(report=report):
                self.assertEqual(self._run(github_job("ubuntu-latest", run, report)), reported)
        flagged = self._run(github_job("ubuntu-latest", run, "coverage report --fail-under=90"))
        self.assertEqual(flagged, Result.passed("branch coverage is gated with coverage.py"))
        setting = {"pyproject.toml": "[tool.coverage.report]\nfail_under = 99\n"}
        gated = self._run({**setting, **github_job("ubuntu-latest", run, "coverage report")})
        self.assertEqual(gated, Result.passed("branch coverage is gated with coverage.py"))
        # A report in another job reports nothing of this job's branches.
        other = {
            **github_job("ubuntu-latest", run),
            ".github/workflows/r.yml": github_job("x", "coverage report")[GITHUB_WORKFLOW],
        }
        self.assertEqual(
            self._run(other).message,
            "branch coverage is measured with coverage.py, but no threshold fails CI when it falls",
        )

    def test_pytest_cov_branch_passes_with_a_threshold(self) -> None:
        result = self._run(github_job("ubuntu-latest", "pytest --cov=app --cov-branch"))
        expected = Result.failed(
            "branch coverage is reported with pytest-cov, but no threshold fails CI when it falls",
            _gate_hint("pytest --cov-fail-under"),
            cause="report-only",
        )
        self.assertEqual(result, expected)
        gated = self._run(github_job("ubuntu-latest", "pytest --cov=app --cov-branch --cov-fail-under=95"))
        self.assertEqual(gated, Result.passed("branch coverage is gated with pytest-cov"))

    def test_the_branch_setting_counts_where_coverage_py_reads_it(self) -> None:
        sections = {
            "pyproject.toml": "[tool.coverage.run]",
            ".coveragerc": "[run]",
            "setup.cfg": "[coverage:run]",
            "tox.ini": "[coverage:run]",
        }
        for name, section in sections.items():
            for line in ("coverage run -m pytest", "pytest --cov"):
                with self.subTest(name, line=line):
                    files = {name: f"{section}\nbranch = true\n"}
                    result = self._run({**files, **github_job("ubuntu-latest", line)})
                    self.assertTrue(result.message.startswith("branch coverage is "), result)
        named = {"ci/coverage.ini": "[run]\nbranch = on\n", **github_job("x", "coverage run --rcfile=ci/coverage.ini")}
        self.assertTrue(self._run(named).message.startswith("branch coverage is "))

    def test_covdefaults_turns_on_branches_and_fails_under_100(self) -> None:
        """covdefaults (#882) sets `branch = True` and, unless the configuration sets one, `fail_under = 100`."""
        gated = {
            "coverage.py": "branch coverage is gated with coverage.py",
            "pytest-cov": "branch coverage is gated with pytest-cov",
        }
        plugins = {
            ".coveragerc": "[run]\nplugins = covdefaults\n",
            "setup.cfg": "[coverage:run]\nplugins =\n    covdefaults\n",
            "pyproject.toml": '[tool.coverage.run]\nplugins = ["covdefaults"]\n',
        }
        for name, configuration in plugins.items():
            for tool, lines in (
                ("coverage.py", ("coverage run -m pytest", "coverage report")),
                ("pytest-cov", ("pytest --cov",)),
            ):
                with self.subTest(name, tool=tool):
                    result = self._run({name: configuration, **github_job("ubuntu-latest", *lines)})
                    self.assertEqual((result.status, result.message), (Status.PASS, gated[tool]))
        # Its own fail_under wins: at 0 it gates nothing.
        own = {".coveragerc": "[run]\nplugins = covdefaults\n[report]\nfail_under = 0\n"}
        result = self._run({**own, **github_job("ubuntu-latest", "coverage run -m pytest", "coverage report")})
        note = "coverage.py's threshold fails no run (report.fail_under: 0): in place but not enforced"
        self.assertEqual((result.status, result.details[-1]), (Status.FAIL, note))
        # Measured by `coverage run` alone, on branches; another plugin is not covdefaults.
        measured = self._run({".coveragerc": "[run]\nplugins = covdefaults\n", **github_job("x", "coverage run -m x")})
        self.assertEqual(measured.message.split(",")[0], "branch coverage is measured with coverage.py")
        other = self._run({".coveragerc": "[run]\nplugins = covdefaults_x\n", **github_job("x", "pytest --cov")})
        self.assertEqual(other.message, "coverage is measured, but not branch coverage, and no threshold fails CI")

    def test_coverage_py_reads_the_settings_it_uses(self) -> None:
        """A run reads the branch setting and covdefaults; a report also `fail_under`."""
        commands = {
            "coverage.py": "coverage run -m x",
            "coverage report": "coverage report",
            "pytest-cov": "pytest --cov",
        }
        cases = {
            "branch": ("[run]\nbranch = true\n", {"coverage.py", "coverage report", "pytest-cov"}),
            "covdefaults": ("[run]\nplugins = covdefaults\n", {"coverage.py", "coverage report", "pytest-cov"}),
            "fail_under": ("[report]\nfail_under = 90\n", {"coverage report", "pytest-cov"}),
        }
        for case, (configuration, readers) in cases.items():
            for name, command in commands.items():
                with self.subTest(case, command=command):
                    files = {"app.py": "", ".coveragerc": configuration, **github_job("x", command)}
                    with temp_project(files) as root:
                        [run] = [
                            run
                            for run in make_context(root).facts.of(ToolRun)
                            if run.tool in ("coverage.py", "pytest-cov")
                        ]
                    self.assertEqual(run.read, (".coveragerc",) if name in readers else ())

    def test_covdefaults_counts_in_the_file_named(self) -> None:
        named = {"ci/cov.ini": "[run]\nplugins = covdefaults\n", ".coveragerc": "[run]\nsource = app\n"}
        for lines in (
            ("coverage run --rcfile=ci/cov.ini -m x", "coverage report --rcfile=ci/cov.ini"),
            ("pytest --cov --cov-config=ci/cov.ini",),
            ("cd ci && pytest --cov --cov-config=cov.ini",),
        ):
            with self.subTest(lines=lines):
                self.assertEqual(self._run({**named, **github_job("ubuntu-latest", *lines)}).status, Status.PASS)
        threshold = {
            "ci/cov.ini": "[run]\nbranch = true\n[report]\nfail_under = 90\n",
            ".coveragerc": "[run]\nbranch = true\n",
        }
        lines = ("coverage run --rcfile=ci/cov.ini -m x", "coverage report --rcfile=ci/cov.ini")
        self.assertEqual(self._run({**threshold, **github_job("ubuntu-latest", *lines)}).status, Status.PASS)

    def test_a_setting_counts_only_when_ci_runs_what_reads_it(self) -> None:
        setting = {"pyproject.toml": "[tool.coverage.run]\nbranch = true\n"}
        self.assertEqual(self._run(setting).status, Status.FAIL)
        # coverage.py reads .coveragerc, when there is one, and nothing else.
        rc = {**setting, ".coveragerc": "[run]\nsource = app\n", **github_job("ubuntu-latest", "coverage run -m x")}
        self.assertEqual(self._run(rc).status, Status.FAIL)

    def test_pytest_cov_reads_the_coverage_settings_it_is_given(self) -> None:
        gated = Result.passed("branch coverage is gated with pytest-cov")
        named = {"ci/cov.ini": "[run]\nbranch = on\n[report]\nfail_under = 90\n", ".coveragerc": "[run]\nbranch = no\n"}
        for line in ("pytest --cov --cov-config=ci/cov.ini", "py.test --cov --cov-config ci/cov.ini"):
            with self.subTest(line=line):
                self.assertEqual(self._run({**named, **github_job("ubuntu-latest", line)}), gated)
        # Without --cov-config it reads .coveragerc, whose fail_under gates.
        self.assertEqual(self._run({**named, **github_job("ubuntu-latest", "pytest --cov")}).status, Status.FAIL)
        rc = {".coveragerc": "[run]\nbranch = true\n[report]\nfail_under = 80\n"}
        self.assertEqual(self._run({**rc, **github_job("ubuntu-latest", "pytest --cov")}), gated)

    def test_pytest_options_from_its_configuration(self) -> None:
        for files in (
            {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = ["--cov=app", "--cov-branch"]\n'},
            {"pytest.ini": "[pytest]\naddopts = --cov=app\n", ".coveragerc": "[run]\nbranch = true\n"},
            {"tox.ini": "[pytest]\naddopts = --cov=app --cov-branch\n"},
        ):
            with self.subTest(files=files):
                result = self._run({**files, **github_job("ubuntu-latest", "uv run --with pytest-cov pytest")})
                self.assertEqual(result.message.split(",")[0], "branch coverage is reported with pytest-cov")
        # pytest reads the configuration where it runs (#913).
        sub = {"sub/pytest.ini": "[pytest]\naddopts = --cov=app --cov-branch\n"}
        for line, found in (("cd sub && pytest", True), ("pytest", False)):
            with self.subTest(line=line):
                message = self._run({**sub, **github_job("ubuntu-latest", line)}).message
                self.assertEqual(message.startswith("branch coverage is reported with pytest-cov"), found, message)

    def test_python_runs_a_module_as_its_command(self) -> None:
        for line in (
            "python -u -mcoverage run --branch -m x",
            "python3.12 -W error -X dev -m pytest --cov --cov-branch",
        ):
            with self.subTest(line=line):
                self.assertTrue(self._run(github_job("ubuntu-latest", line)).message.startswith("branch coverage is "))
        for line in ("python -c 'import coverage' --branch", "python -m", "python -W error", "python cov.py --branch"):
            with self.subTest(line=line):
                result = self._run(github_job("ubuntu-latest", line))
                self.assertEqual(result.message, "no branch coverage measurement found in what CI runs")

    def test_settings_that_do_not_parse_are_unknown(self) -> None:
        broken = {"setup.cfg": "[coverage:run\nbranch = true\n", **github_job("ubuntu-latest", "coverage run -m x")}
        result = self._run(broken)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(result.details[0].startswith("not read: the coverage.py settings: "), result.details)
        # Settings of tools that do not measure the language's coverage do not matter.
        unrelated = {"phpunit.xml": "<phpunit>", **github_job("ubuntu-latest", "coverage run --branch -m x")}
        self.assertTrue(self._run(unrelated).message.startswith("branch coverage is measured"))

    def test_line_coverage_fails(self) -> None:
        result = self._run(
            {**github_job("ubuntu-latest", "coverage run -m pytest"), "setup.cfg": "[coverage:run]\nbranch = false\n"}
        )
        self.assertEqual(
            result,
            Result.failed(
                "coverage is measured, but not branch coverage, and no threshold fails CI",
                "line coverage is measured with coverage.py",
                "consider measuring branch coverage in CI: coverage run --branch, pytest --cov --cov-branch",
                cause="report-only",
            ),
        )

    def test_c_and_cxx_branch_coverage_does_not_count(self) -> None:  # duplicate: ok
        self.assertEqual(self._run(WELL_CONFIGURED).status, Status.FAIL)

    def test_well_configured_python_project_passes(self) -> None:
        self.assertEqual(self._run(dict(WELL_CONFIGURED_PYTHON)).status, Status.PASS)


RUST_PATH_HINT = "consider adding path coverage (e.g. cargo llvm-cov --mcdc, RUSTFLAGS=-Zcoverage-options=mcdc)"


# A run tarpaulin's threshold enforces: line coverage, not branches.
TARPAULIN_ENFORCED = (
    Status.WARN,
    "coverage is enforced, but not branch coverage",
    (
        "line coverage is gated with cargo-tarpaulin",
        "consider measuring branch coverage in CI: cargo llvm-cov --branch, cargo tarpaulin --branch, grcov --branch",
    ),
)


class RustCoverageTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, coverage, files, RUST)

    def test_gated_branch_coverage_tools_in_any_ci_pass_and_suggest_mcdc(self) -> None:
        tools = {
            "cargo-llvm-cov": "cargo +nightly llvm-cov --branch --lcov",
            "cargo-tarpaulin": "cargo tarpaulin --branch --out xml",
            "grcov": "grcov . --binary-path target/debug --branch -o lcov.info",
        }
        for provider in CI_FILES:
            for tool, command in tools.items():
                with self.subTest(ci=provider, tool=tool):
                    result = self._run({**CODECOV_TARGET, **ci_running(provider, command, "codecov")})
                    expected = Result.passed(f"branch coverage is gated with {tool}", RUST_PATH_HINT)
                    assert_in_ci(self, provider, result, expected)

    def test_mcdc_coverage_is_reported_as_a_bonus(self) -> None:
        self.assertEqual(
            self._run(dict(WELL_CONFIGURED_RUST)),
            Result.passed(
                "branch coverage is gated with cargo-llvm-cov; path coverage bonus: gated with cargo-llvm-cov"
            ),
        )
        flags = github_job(
            "ubuntu-latest", 'RUSTFLAGS="-Zcoverage-options=mcdc" cargo +nightly llvm-cov --branch', "codecov"
        )
        self.assertEqual(
            self._run({**CODECOV_TARGET, **flags}).message.rsplit(": ", 1)[1],
            "gated with rustc MC/DC",
        )
        # A line threshold where branches are measured enforces line coverage only.
        line_gated = self._run(github_job("ubuntu-latest", "cargo llvm-cov --branch --fail-under-lines 90"))
        self.assertEqual(line_gated.status, Status.WARN, line_gated)

    def test_tarpaulin_s_threshold_enforces_line_coverage(self) -> None:
        """`--fail-under`, or `fail-under` in the configuration it reads (#918); a threshold of 0 gates nothing."""
        cases = {
            "option": github_job("ubuntu-latest", "cargo tarpaulin --fail-under 80"),
            "tarpaulin.toml": {
                **github_job("ubuntu-latest", "cargo tarpaulin"),
                "tarpaulin.toml": "[report]\nfail-under = 80\n",
            },
            ".tarpaulin.toml": {
                **github_job("ubuntu-latest", "cargo tarpaulin"),
                ".tarpaulin.toml": "[ci]\nfail-under = 80\n",
            },
            "named": {
                **github_job("ubuntu-latest", "cargo tarpaulin --config ci/tarpaulin.toml"),
                "ci/tarpaulin.toml": "[ci]\nfail-under = 80\n",
                "tarpaulin.toml": "[r]\nverbose = true\n",
            },
        }
        for case, files in cases.items():
            with self.subTest(case=case):
                found = self._run(files)
                self.assertEqual((found.status, found.message, found.details), TARPAULIN_ENFORCED)

    def test_tarpaulin_reads_the_configuration_where_it_runs(self) -> None:
        """The file `--config` names, or the default one, where tarpaulin runs; one elsewhere, or a key outside a table,
        is not read."""
        named = github_job("ubuntu-latest", "cargo tarpaulin --config ci/tarpaulin.toml")
        not_read = {**named, "ci/tarpaulin.toml": "[ci]\nverbose = true\n", "tarpaulin.toml": "[r]\nfail-under = 80\n"}
        elsewhere = {**github_job("ubuntu-latest", "cargo tarpaulin"), "other/tarpaulin.toml": "[r]\nfail-under = 80\n"}
        top_level = {**github_job("ubuntu-latest", "cargo tarpaulin"), "tarpaulin.toml": "fail-under = 80\n"}
        for case, files in {"not named": not_read, "elsewhere": elsewhere, "top level": top_level}.items():
            with self.subTest(case=case):
                self.assertEqual(self._run(files).details[0], "line coverage is reported with cargo-tarpaulin")
        in_crate = {
            "default": ("cd crate && cargo tarpaulin", "crate/tarpaulin.toml"),
            "named": ("cd crate && cargo tarpaulin --config ci.toml", "crate/ci.toml"),
        }
        for case, (command, path) in in_crate.items():
            with self.subTest(case=case):
                found = self._run({**github_job("ubuntu-latest", command), path: "[r]\nfail-under = 80\n"})
                self.assertEqual(found.details[0], "line coverage is gated with cargo-tarpaulin")

    def test_tarpaulin_reads_the_configuration_of_the_project_it_covers(self) -> None:
        """The default file is in the project's root: beside the manifest `--manifest-path` names, or the `--root`;
        `--ignore-config` reads none (#918)."""
        config = "[r]\nfail-under = 80\n"
        cases = {
            "manifest": ("cargo tarpaulin --manifest-path crate/Cargo.toml", "crate/tarpaulin.toml", "gated"),
            "root": ("cargo tarpaulin --root crate", "crate/.tarpaulin.toml", "gated"),
            "ignored": ("cargo tarpaulin --ignore-config", "tarpaulin.toml", "reported"),
            "ignored, named": ("cargo tarpaulin --ignore-config --config ci.toml", "ci.toml", "reported"),
        }
        for case, (command, path, rung) in cases.items():
            with self.subTest(case=case):
                found = self._run({**github_job("ubuntu-latest", command), path: config})
                self.assertEqual(found.details[0], f"line coverage is {rung} with cargo-tarpaulin")

    def test_a_tarpaulin_threshold_that_is_no_number_is_unknown(self) -> None:
        """`--fail-under $MIN`, or a `fail-under` that is no number, may fail CI or not (#812)."""
        for files, given in (
            (github_job("ubuntu-latest", "cargo tarpaulin --fail-under $MIN"), "--fail-under=$MIN"),
            (
                {**github_job("ubuntu-latest", "cargo tarpaulin"), "tarpaulin.toml": '[r]\nfail-under = "x"\n'},
                "r.fail-under: x",
            ),
        ):
            with self.subTest(given=given):
                found = self._run(files)
                self.assertEqual(found.status, Status.UNKNOWN, found)
                self.assertIn(f"whether a threshold fails CI: {given}, not a number", " ".join(found.details), found)

    def test_a_tarpaulin_threshold_of_zero_fails_no_run(self) -> None:
        for files in (
            github_job("ubuntu-latest", "cargo tarpaulin -b --fail-under 0"),
            {**github_job("ubuntu-latest", "cargo tarpaulin --branch"), "tarpaulin.toml": "[r]\nfail-under = 0\n"},
        ):
            with self.subTest(files=files):
                found = self._run(files)
                self.assertEqual(found.causes, ("cant-fail",))
                self.assertRegex(
                    found.details[-1],
                    r"^cargo-tarpaulin's threshold fails no run \((--fail-under=0|r\.fail-under: 0)\)",
                )

    def test_a_tarpaulin_configuration_read_is_named(self) -> None:
        files = {**github_job("ubuntu-latest", "cargo tarpaulin"), "tarpaulin.toml": "[r]\nfail-under = 80\n"}
        crate = {"Cargo.toml": "[package]\nname = 'a'\n", "src/lib.rs": ""}
        with temp_project({**files, **crate}) as root:
            runs = make_context(root).facts.of(ToolRun)
        self.assertEqual([run.read for run in runs if run.tool == "cargo-tarpaulin"], [("tarpaulin.toml",)])

    def test_line_coverage_fails(self) -> None:
        result = self._run(github_job("ubuntu-latest", "cargo llvm-cov --lcov"))
        self.assertEqual(
            result,
            Result.failed(
                "coverage is measured, but not branch coverage, and no threshold fails CI",
                "line coverage is reported with cargo-llvm-cov",
                "region coverage is reported with cargo-llvm-cov",
                "consider measuring branch coverage in CI: cargo llvm-cov --branch, cargo tarpaulin --branch, "
                "grcov --branch",
                cause="report-only",
            ),
        )


def _after_merge(*steps: str) -> str:
    """A GitHub workflow run only after merge, whose one job runs `steps`."""
    return github_job("ubuntu-latest", *steps, on=PUSH_TO_MAIN)[GITHUB_WORKFLOW]


class AfterMergeTests(unittest.TestCase):
    """Coverage measured only after merge is seen (upstream #739)."""

    MEASURED = "pytest --cov=app --cov-branch"
    GATED = f"{MEASURED} --cov-fail-under=80"

    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, coverage, files, PYTHON)

    def test_a_threshold_only_after_merge_warns(self) -> None:
        result = self._run({GITHUB_WORKFLOW: _after_merge(self.GATED)})
        self.assertEqual((result.status, result.message, result.causes), (Status.WARN, LATE, ("after-merge",)))
        self.assertIn("pytest-cov runs in CI but cannot fail it (it runs only after merge (on: push))", result.details)

    def test_a_threshold_only_after_merge_warns_beside_a_report_before_it(self) -> None:
        files = {**github_job("ubuntu-latest", self.MEASURED), ".github/workflows/main.yml": _after_merge(self.GATED)}
        result = self._run(files)
        self.assertEqual((result.status, result.message), (Status.WARN, LATE))

    def test_a_run_that_gates_nothing_is_judged_after_merge_as_before_it(self) -> None:
        """A report with no threshold fails before merge, so it is no late gate (upstream #730)."""
        for command in (self.MEASURED, f"{self.MEASURED} --cov-fail-under=0", "pytest --cov=app"):
            with self.subTest(command=command):
                before = self._run(github_job("ubuntu-latest", command))
                self.assertEqual(before.status, Status.FAIL)
                self.assertEqual(self._run({GITHUB_WORKFLOW: _after_merge(command)}), before)

    def test_a_coverage_service_s_target_only_after_merge_warns(self) -> None:
        files = {**CODECOV_TARGET, GITHUB_WORKFLOW: _after_merge(self.MEASURED, "codecov")}
        self.assertEqual(self._run(files).message, LATE)

    def test_the_answer_about_auxiliary_code_reads_that_code_s_runs(self) -> None:
        sources = {"src/main.cpp": "int main() { return 0; }\n", "scripts/gen.py": "print(1)\n"}
        gated = "pytest --cov=scripts --cov-branch --cov-fail-under=80"
        for workflow, found in (
            (_after_merge(gated), ((), (("pytest-cov", "it runs only after merge (on: push)"),))),
            (github_job("ubuntu-latest", gated)[GITHUB_WORKFLOW], (("pytest-cov",), ())),
        ):
            with self.subTest(workflow=workflow), temp_project({**sources, GITHUB_WORKFLOW: workflow}) as root:
                [answer] = language_coverage("Python", make_context(root, auxiliary=("python",)).facts).units
                self.assertEqual((answer[Granularity.BRANCH].gated, answer.advised()), found)

    def test_a_threshold_before_merge_passes_whatever_runs_after_it(self) -> None:
        files = {**github_job("ubuntu-latest", self.GATED), ".github/workflows/main.yml": _after_merge(self.GATED)}
        self.assertEqual(self._run(files), Result.passed("branch coverage is gated with pytest-cov"))


class MixedLanguageCoverageTests(unittest.TestCase):
    def test_every_language_needs_branch_coverage_and_findings_are_labelled(self) -> None:
        result = run_as(self, coverage, dict(WELL_CONFIGURED), CXX, PYTHON)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "C++: branch coverage is gated with gcovr; path coverage bonus: measured with gcc -fcondition-coverage "
            "(not reported); Python: no branch coverage measurement found in what CI runs",
        )

    def test_passes_when_every_language_reports_branch_coverage(self) -> None:
        steps = ("coverage run --branch -m x", "coverage report --fail-under=90")
        python = {".github/workflows/python.yml": github_job("x", *steps)[GITHUB_WORKFLOW]}
        files = {**WELL_CONFIGURED, **python}
        self.assertEqual(run_as(self, coverage, files, CXX, PYTHON).status, Status.PASS)


class MissingCoverageTests(unittest.TestCase):
    """Required coverage not measured: what coarser coverage is, and how to measure it."""

    def test_an_unknown_keeps_the_coarser_coverage_and_a_hint_without_tools(self) -> None:
        answer = CoverageAnswer(
            language="C",
            granularities={
                Granularity.LINE: GranularityAnswer(answer=Answer.YES, tools=("gcov",)),
                Granularity.BRANCH: GranularityAnswer(answer=Answer.UNKNOWN),
            },
            unknowns=("ci.yml: not read",),
        )
        self.assertEqual(
            judge_coverage(answer, allow_unknown=False),
            unknown(
                "whether CI measures branch coverage",
                ("ci.yml: not read",),
                "line coverage is measured with gcov",
                "consider measuring branch coverage in CI",
            ),
        )
