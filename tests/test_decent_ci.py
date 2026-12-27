"""decent_ci (upstream #779): each `compilers` entry of its files is a job, running what decent_ci's code runs for it
(lefticus/decent_ci `lib/`): a CMake configure, build and CTest, lcov, cppcheck, or a custom check's commands."""

from __future__ import annotations

import unittest
from dataclasses import replace

from project_validator.checks.tests_run import tests_run
from project_validator.core import Options, Status
from project_validator.facts import CiJob, Command, Fact, Origin, Unknown
from project_validator.facts.exit_status import AFTER_MERGE
from project_validator.facts.tools import ABOVE_THRESHOLD, TOLERATES_FAILURES
from project_validator.yaml_support import load as load_yaml
from tests.support import ci_jobs, make_context, project_facts, temp_project

CMAKE = {"CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\nenable_testing()\n"}
# EnergyPlus's (9b94623), shortened: its settings in the shared file, its builds in one file per OS.
SHARED = "results_repository : o/results\ntest_warn_limit: 95\n"
LINUX = (
    "compilers:\n"
    '  - name: "gcc"\n    version: "13.3"\n    cmake_extra_flags: -DBUILD_TESTING:BOOL=ON\n'
    '  - name: "gcc"\n    version: "13.3"\n    build_type: RelWithDebInfo\n    coverage_enabled: true\n'
    '    coverage_base_dir: src/app\n    coverage_warn_limit: 40.0\n    ctest_filter: -E "integration.*"\n'
)
WINDOWS = "compilers:\n  - name: Visual Studio\n    version: 16\n"


def _commands(files: dict[str, str]) -> list[tuple[str, tuple[str, ...], str | None, str]]:
    return [(found.job, found.argv, found.directory, found.advisory) for found in project_facts(files).of(Command)]


class DecentCiTests(unittest.TestCase):
    def test_each_entry_is_a_job_on_the_os_its_file_names(self) -> None:
        files = {**CMAKE, ".decent_ci.yaml": SHARED, ".decent_ci-Linux.yaml": LINUX, ".decent_ci-Windows.yaml": WINDOWS}
        jobs = ci_jobs(files)
        self.assertEqual(
            sorted((job.os, sorted(job.compilers)) for job in jobs),
            [("linux", ["gcc"]), ("linux", ["gcc"]), ("windows", ["msvc"])],
        )
        self.assertEqual({fact.provider for fact in project_facts(files).of(CiJob)}, {"decent_ci"})

    def test_the_shared_file_s_builds_run_on_each_os_a_file_names(self) -> None:
        """#779: decent_ci reads the shared file under each OS's: its builds run where an OS file adds none."""
        shared = "compilers:\n  - name: clang\n    version: 18\n"
        files = {**CMAKE, ".decent_ci.yaml": shared, ".decent_ci-Linux.yaml": "test_warn_limit: 95\n"}
        files[".decent_ci-Windows.yaml"] = WINDOWS
        self.assertEqual(
            sorted((job.os, sorted(job.compilers)) for job in ci_jobs(files)),
            [("linux", ["clang"]), ("windows", ["msvc"])],
        )
        # No OS file: the machines' OS is not known.
        self.assertEqual([job.os for job in ci_jobs({**CMAKE, ".decent_ci.yaml": shared})], ["unknown"])

    def test_a_test_warn_limit_not_a_number_is_not_read(self) -> None:
        """#779: `90%` or `true` is no share: decent_ci tolerates failures up to a share not read."""
        for limit, shown in (('"90%"', "90%"), ("true", "true"), ("[90]", "[90]")):
            with self.subTest(limit=limit):
                files = {**CMAKE, ".decent_ci.yaml": f"test_warn_limit: {limit}\n", ".decent_ci-Linux.yaml": LINUX}
                ctest = [found[3] for found in _commands(files) if found[1][:1] == ("ctest",)]
                given = f"the share test_warn_limit gives ({shown}, not read)"
                self.assertEqual(ctest[0], f"{TOLERATES_FAILURES}: decent_ci fails it only when {given} or fewer pass")

    def test_tests_it_lets_fail_up_to_a_share_not_read_are_unknown(self) -> None:
        """#779: whether decent_ci tolerates a failure is not known when its share is not read; WARN when allowed."""
        cmake = CMAKE["CMakeLists.txt"] + "add_executable(t t.cpp)\nadd_test(NAME t COMMAND t)\n"
        files = {"CMakeLists.txt": cmake, "t.cpp": "int main() { return 0; }\n", ".decent_ci-Linux.yaml": WINDOWS}
        files[".decent_ci.yaml"] = 'test_warn_limit: "90%"\n'
        with temp_project(files) as root:
            result = tests_run.run(make_context(root))
            allowed = tests_run.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(result.status, Status.UNKNOWN, result)
        self.assertEqual(allowed.status, Status.WARN, allowed)

    def test_a_build_configures_builds_and_tests_with_cmake(self) -> None:
        files = {**CMAKE, ".decent_ci.yaml": SHARED, ".decent_ci-Linux.yaml": LINUX}
        tolerated = f"{TOLERATES_FAILURES}: decent_ci fails it only when 95% or fewer pass (test_warn_limit)"
        first = [found[1:] for found in _commands(files) if found[0] == ".decent_ci-Linux.yaml#0"]
        self.assertEqual(
            first,
            [
                (("cmake", "..", "-DBUILD_TESTING:BOOL=ON", "-DCMAKE_BUILD_TYPE:STRING=Release"), "build", ""),
                (("cmake", "--build", ".", "--config", "Release"), "build", ""),
                (("ctest", "-D", "ExperimentalTest", "-C", "Release"), "build", tolerated),
            ],
        )

    def test_tests_it_lets_fail_warn(self) -> None:
        cmake = CMAKE["CMakeLists.txt"] + "add_executable(t t.cpp)\nadd_test(NAME t COMMAND t)\n"
        files = {"CMakeLists.txt": cmake, "t.cpp": "int main() { return 0; }\n", ".decent_ci-Linux.yaml": WINDOWS}
        with temp_project(files) as root:
            result = tests_run.run(make_context(root))
        self.assertEqual(
            (result.status, result.message),
            (
                Status.WARN,
                "ctest runs, but passes with some tests failing: decent_ci fails it only when 90% or fewer pass "
                "(test_warn_limit)",
            ),
        )

    def test_coverage_fails_below_its_warn_limit(self) -> None:
        files = {**CMAKE, ".decent_ci-Linux.yaml": LINUX}
        second = [found[1] for found in _commands(files) if found[0] == ".decent_ci-Linux.yaml#1"]
        self.assertIn(("ctest", "-D", "ExperimentalTest", "-C", "RelWithDebInfo", "-E", "integration.*"), second)
        self.assertIn(
            ("lcov", "-c", "-d", ".", "-o", "lcov.output", "--no-external", "--base-directory", "../src/app"), second
        )
        self.assertIn(("genhtml", "lcov.output", "-o", "lcov-html", "--fail-under-lines", "40.0"), second)

    def test_tests_that_must_all_pass_are_not_tolerated(self) -> None:
        files = {**CMAKE, ".decent_ci.yaml": "test_warn_limit: 100\n", ".decent_ci-Linux.yaml": WINDOWS}
        [ctest] = [found for found in _commands(files) if found[1][0] == "ctest"]
        self.assertEqual(ctest[3], "")

    def test_cppcheck_and_custom_checks_fail_only_on_errors(self) -> None:
        checks = (
            "compilers:\n  - name: cppcheck\n    compiler_extra_flags: --inline-suppr\n"
            "  - name: custom_check\n    commands:\n      - scripts/check_format.py\n"
            # Its commands are a list: a word alone is none.
            "  - name: custom_check\n    commands: make lint\n"
        )
        found = [
            (argv, directory, advisory) for _, argv, directory, advisory in _commands({".decent_ci-Linux.yaml": checks})
        ]
        self.assertEqual(
            found,
            [
                (("cppcheck", "--error-exitcode=1", "--inline-suppr", "."), ".", ABOVE_THRESHOLD),
                (("scripts/check_format.py", "build"), ".", ABOVE_THRESHOLD),
            ],
        )

    def test_a_release_only_build_runs_after_merge(self) -> None:
        files = {**CMAKE, ".decent_ci-Linux.yaml": "compilers:\n  - name: gcc\n    release_only: true\n"}
        self.assertEqual(
            {advisory for *_, advisory in _commands(files)}, {f"{AFTER_MERGE} (decent_ci's release_only: a release)"}
        )

    def test_the_shared_file_s_own_builds_run_on_any_os(self) -> None:
        jobs = ci_jobs({**CMAKE, ".decent_ci.yaml": "compilers:\n  - name: clang\n"})
        self.assertEqual([(job.os, sorted(job.compilers)) for job in jobs], [("unknown", ["clang"])])

    def test_a_file_without_builds_runs_nothing(self) -> None:
        facts = project_facts({**CMAKE, ".decent_ci.yaml": SHARED, ".decent_ci-Linux.yaml": "compilers: oops\n"})
        self.assertEqual((facts.of(CiJob), facts.of(Command)), ((), ()))


def _facts(path: str, files: dict[str, str]) -> list[Fact]:
    """decent_ci's facts of `path`, its other files loaded from `files`."""
    from project_validator.ci.decent_ci import decent_ci_facts

    def load(name: str) -> object:
        return load_yaml(files[name]) if name in files else None

    return list(decent_ci_facts(path, load(path), load))


class DecentCiFactsTests(unittest.TestCase):
    """Each fact in full, read from one file as the provider reads it (#779)."""

    def test_a_job_s_fact_names_its_entry(self) -> None:
        files = {".decent_ci-Linux.yaml": "compilers:\n  - just a string\n  - name: gcc\n    version: 13.3\n"}
        [job] = [fact for fact in _facts(".decent_ci-Linux.yaml", files) if isinstance(fact, CiJob)]
        origin = Origin(path=".decent_ci-Linux.yaml", at=("compilers", 1))
        expected = CiJob(origin=origin, id=".decent_ci-Linux.yaml#1", provider="decent_ci", name="gcc 13.3", os="linux")
        self.assertEqual(job, replace(expected, matrix={"compiler": "gcc"}))

    def test_an_os_file_s_name_gives_its_os_and_its_settings_read_over_those_before(self) -> None:
        """`.decent_ci-Linux-24.04.yaml` reads the shared file, then the OS's, then itself; `.yaml` is no file of it."""
        files = {
            ".yaml": 'test_warn_limit: "80%"\n',
            ".decent_ci-Linux.yaml": 'test_warn_limit: "90%"\n',
            ".decent_ci-Linux-24.04.yaml": "compilers:\n  - name: gcc\n",
            ".decent_ci-Solaris.yaml": "compilers:\n  - name: gcc\n",
        }
        facts = _facts(".decent_ci-Linux-24.04.yaml", files)
        self.assertEqual([fact.os for fact in facts if isinstance(fact, CiJob)], ["linux"])
        [unknown] = [fact for fact in facts if isinstance(fact, Unknown)]
        origin = Origin(path=".decent_ci-Linux-24.04.yaml", at=("compilers", 0))
        self.assertEqual(
            unknown,
            Unknown(
                origin=origin,
                subject="the share of tests decent_ci lets fail",
                reason="test_warn_limit: 90%",
                job=".decent_ci-Linux-24.04.yaml#0",
            ),
        )
        solaris = _facts(".decent_ci-Solaris.yaml", files)
        self.assertEqual([fact.os for fact in solaris if isinstance(fact, CiJob)], ["unknown"])
        # `.yaml`'s limit, which no file of it sets, is not read.
        self.assertEqual([fact for fact in solaris if isinstance(fact, Unknown)], [])

    def test_the_shared_file_s_jobs_are_tagged_by_os_when_on_several(self) -> None:
        """#779: on two OSes, each OS file's settings read over the shared file's; on one, no tag."""
        shared = "compilers:\n  - name: clang\n"
        files = {".decent_ci.yaml": shared, ".decent_ci-Linux.yaml": 'test_warn_limit: "90%"\n'}
        files[".decent_ci-Windows.yaml"] = "test_warn_limit: 95\n"
        facts = _facts(".decent_ci.yaml", files)
        self.assertEqual(
            [(fact.id, fact.os) for fact in facts if isinstance(fact, CiJob)],
            [(".decent_ci.yaml#linux#0", "linux"), (".decent_ci.yaml#windows#0", "windows")],
        )
        self.assertEqual([fact.job for fact in facts if isinstance(fact, Unknown)], [".decent_ci.yaml#linux#0"])
        one = _facts(".decent_ci.yaml", {".decent_ci.yaml": shared, ".decent_ci-Linux.yaml": "x: 1\n"})
        self.assertEqual([fact.id for fact in one if isinstance(fact, CiJob)], [".decent_ci.yaml#0"])

    def test_a_coverage_build_runs_lcov_in_the_build_folder(self) -> None:
        files = {".decent_ci-Linux.yaml": "compilers:\n  - name: gcc\n    coverage_enabled: true\n"}
        found = [
            (fact.argv[0], fact.directory, fact.advisory)
            for fact in _facts(".decent_ci-Linux.yaml", files)
            if isinstance(fact, Command) and fact.argv[0] in ("lcov", "genhtml")
        ]
        self.assertEqual(found, [("lcov", "build", ""), ("genhtml", "build", "")])

    def test_each_line_runs_in_its_own_shell_without_errexit(self) -> None:
        """decent_ci runs each line with `sh -c` (`lib/runners.rb`): in `a; b`, a's failure fails nothing."""
        files = {".decent_ci-Linux.yaml": "compilers:\n  - name: gcc\n    cmake_extra_flags: -DX=1; true\n"}
        [configure] = [
            fact
            for fact in _facts(".decent_ci-Linux.yaml", files)
            if isinstance(fact, Command) and fact.argv[:2] == ("cmake", "..")
        ]
        self.assertTrue(configure.advisory, configure)

    def test_settings_of_other_kinds_are_not_read(self) -> None:
        """A share that is a list is shown, not compared; a check's commands that are no list run nothing; a file
        that is no mapping, or whose compilers are no list, gives nothing."""
        files = {".decent_ci-Linux.yaml": "test_warn_limit: [90]\ncompilers:\n  - name: gcc\n"}
        files[".decent_ci-Windows.yaml"] = "compilers:\n  - name: custom_check\n    commands: make lint\n"
        reasons = [fact.reason for fact in _facts(".decent_ci-Linux.yaml", files) if isinstance(fact, Unknown)]
        self.assertEqual(reasons, ["test_warn_limit: [90]"])
        windows = _facts(".decent_ci-Windows.yaml", files)
        self.assertEqual([fact for fact in windows if isinstance(fact, Command)], [])
        for document in ("- compilers\n", "compilers:\n", "compilers: {gcc: 1}\n"):
            with self.subTest(document=document):
                self.assertEqual(_facts(".decent_ci-Linux.yaml", {".decent_ci-Linux.yaml": document}), [])
