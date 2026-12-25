"""AppVeyor: `appveyor.yml` is read as its build matrix and the commands of each job's phases (upstream #223)."""

from __future__ import annotations

import json
import unittest

from project_validator.facts import CiJob, Command, Facts, Unknown
from tests.support import argvs, ci_jobs, config_facts

# Two environment legs, MinGW and Visual Studio, each building with CMake (glfw's).
GLFW = {
    "image": "Visual Studio 2015",
    "environment": {
        "matrix": [
            {"GENERATOR": "MinGW Makefiles", "BUILD_SHARED_LIBS": "ON", "CFLAGS": "-Werror"},
            {"GENERATOR": "Visual Studio 12 2013", "BUILD_SHARED_LIBS": "OFF", "CFLAGS": "/WX"},
        ]
    },
    "build_script": [
        "set PATH=%PATH:C:\\Program Files\\Git\\usr\\bin;=%",
        'cmake -B build -G "%GENERATOR%" -DBUILD_SHARED_LIBS=%BUILD_SHARED_LIBS%',
        "cmake --build build",
    ],
}


def _facts(config: object, path: str = ".appveyor.yml") -> Facts:
    return config_facts(path, config)


class AppVeyorTests(unittest.TestCase):
    def test_each_environment_leg_is_a_job_running_the_build_script(self) -> None:
        facts = _facts(GLFW)
        jobs = facts.of(CiJob)
        self.assertEqual(
            [(job.os, job.env["GENERATOR"]) for job in jobs],
            [("windows", "MinGW Makefiles"), ("windows", "Visual Studio 12 2013")],
        )
        self.assertIn(("cmake", "-B", "build", "-G", "MinGW Makefiles", "-DBUILD_SHARED_LIBS=ON"), argvs(facts))
        self.assertIn(("cmake", "-B", "build", "-G", "Visual Studio 12 2013", "-DBUILD_SHARED_LIBS=OFF"), argvs(facts))
        self.assertFalse([unknown for unknown in facts.of(Unknown) if "heuristically" in unknown.reason])
        compilers = sorted(
            compiler for job in ci_jobs({".appveyor.yml": json.dumps(GLFW)}) for compiler in job.compilers
        )
        self.assertEqual(compilers, ["gcc", "msvc"])

    def test_the_matrix_is_every_image_platform_and_configuration(self) -> None:
        """AppVeyor sets CONFIGURATION and PLATFORM for each job; `matrix: exclude:` drops a combination and
        `allow_failures` lets one fail."""
        config = {
            "image": ["Visual Studio 2022", "Ubuntu2204"],
            "configuration": ["Debug", "Release"],
            "matrix": {
                "exclude": [{"image": "Ubuntu2204", "configuration": "Debug"}],
                "allow_failures": [{"configuration": "Release", "image": "Ubuntu2204"}],
            },
            "build_script": ["cmake --build build --config %CONFIGURATION%"],
            "test_script": [{"sh": "ctest --test-dir build -C $CONFIGURATION"}],
        }
        facts = _facts(config)
        self.assertEqual(
            sorted((job.os, job.env["CONFIGURATION"]) for job in facts.of(CiJob)),
            [("linux", "Release"), ("windows", "Debug"), ("windows", "Release")],
        )
        linux = next(job.id for job in facts.of(CiJob) if job.os == "linux")
        commands = [(command.argv, command.advisory) for command in facts.of(Command) if command.job == linux]
        self.assertEqual(
            commands,
            [
                (("cmake", "--build", "build", "--config", "Release"), "allowed to fail (matrix.allow_failures)"),
                (("ctest", "--test-dir", "build", "-C", "Release"), "allowed to fail (matrix.allow_failures)"),
            ],
        )

    def test_a_for_section_gives_the_jobs_it_matches_their_own_scripts(self) -> None:
        config = {
            "image": ["Visual Studio 2022", "macos"],
            "build_script": ["build.cmd"],
            "for": [{"matrix": {"only": [{"image": "macos"}]}, "build_script": ["./build.sh"]}],
        }
        facts = _facts(config)
        by_os = {job.os: job.id for job in facts.of(CiJob)}
        scripts = {command.job: command.argv for command in facts.of(Command)}
        self.assertEqual((scripts[by_os["windows"]], scripts[by_os["macos"]]), (("build.cmd",), ("./build.sh",)))

    def test_script_entries_name_their_shell_and_phases_after_the_tests_cannot_fail_the_build(self) -> None:
        config = {
            "install": [{"ps": "Install-Module Pester -Force"}, {"cmd": "pip install -r requirements.txt"}],
            "build": "off",
            "test_script": ["pytest"],
            "on_finish": ["curl -F file=@results.xml https://ci.appveyor.com/api/testresults/junit/x"],
        }
        facts = _facts(config)
        self.assertEqual(
            [(command.argv[0], command.advisory) for command in facts.of(Command)],
            [
                ("Install-Module", ""),
                ("pip", ""),
                ("pytest", ""),
                ("curl", "in on_finish, whose failure AppVeyor ignores"),
            ],
        )

    def test_the_automatic_msbuild_build_is_unknown_unless_it_names_its_project(self) -> None:
        [unknown] = _facts({"image": "Visual Studio 2022", "test_script": ["ctest"]}).of(Unknown)
        self.assertEqual((unknown.subject, unknown.hides), ("the build of job Visual Studio 2022", "commands"))
        named = {"build": {"project": "App.sln"}, "configuration": "Release"}
        self.assertEqual(argvs(_facts(named, "appveyor.yml")), [("msbuild", "App.sln", "/p:Configuration=Release")])

    def test_a_document_that_is_not_a_mapping_has_no_jobs(self) -> None:  # duplicate: ok
        self.assertEqual(_facts(["a"]).of(CiJob), ())


TWO_IMAGES = {
    "image": ["Visual Studio 2019", "Ubuntu"],
    "platform": "x64",
    "configuration": "Release",
    "environment": {"matrix": [{"A": "1", "B": "2"}]},
    "test_script": ["echo 'a b'"],
    "build": {"project": "app.sln"},
}


class JobFactsTests(unittest.TestCase):
    def test_each_job_s_identity_name_matrix_and_commands(self) -> None:
        """Two images: a job each, named by up to four of its values, the Windows one's lines read by cmd and built
        with MSBuild; one job is the file itself."""
        facts = _facts(TWO_IMAGES, "appveyor.yml")
        matrix = {"platform": "x64", "configuration": "Release", "A": "1", "B": "2"}
        self.assertEqual(
            [(job.id, job.provider, job.name, job.os, job.matrix, job.origin.path) for job in facts.of(CiJob)],
            [
                (
                    "appveyor.yml[0]",
                    "AppVeyor",
                    "Visual Studio 2019, x64, Release, 1",
                    "windows",
                    matrix,
                    "appveyor.yml",
                ),
                ("appveyor.yml[1]", "AppVeyor", "Ubuntu, x64, Release, 1", "linux", matrix, "appveyor.yml"),
            ],
        )
        self.assertEqual(
            [(command.job, command.argv) for command in facts.of(Command)],
            [
                ("appveyor.yml[0]", ("echo", "'a", "b'")),
                ("appveyor.yml[0]", ("msbuild", "app.sln", "/p:Configuration=Release")),
                ("appveyor.yml[1]", ("echo", "a b")),
            ],
        )

    def test_one_job_is_the_file_and_an_empty_list_no_value(self) -> None:
        [alone] = _facts({"image": "Ubuntu"}, "appveyor.yml").of(CiJob)
        self.assertEqual((alone.id, alone.name, alone.matrix), ("appveyor.yml", "Ubuntu", {}))
        # An empty list is no value: the default image runs the job, and the name leaves it out.
        [default] = _facts({"image": [], "platform": "x64"}, "appveyor.yml").of(CiJob)
        self.assertEqual((default.name, default.os), ("x64", "windows"))


SECTIONS = {
    "image": ["Ubuntu", "Visual Studio 2019"],
    "configuration": "Debug",
    "platform": "x64",
    "environment": {"G": "plain", "global": {"H": "glob"}, "matrix": [{"A": "1"}, {"A": "2"}, "junk"]},
    "matrix": {"exclude": [{"image": "Ubuntu", "A": "2"}], "allow_failures": [{"A": "2"}]},
    "for": [
        "junk",
        {"matrix": {"only": [{"image": "Ubuntu"}]}, "build_script": ["echo only $G $H %CONFIGURATION%"]},
        {"matrix": {"except": [{"image": "Ubuntu"}]}, "build_script": ["echo win %A%"]},
        {"matrix": "bad", "build_script": ["echo bad"]},
    ],
    "build_script": ["echo base"],
    "install": ["false; echo z"],
    "test_script": [5, {"other": "x"}, {"ps": "Write-Host 'p q'"}],
    "on_finish": ["echo 'f g'"],
}


class SectionTests(unittest.TestCase):
    def test_each_job_has_the_global_matrix_platform_and_configuration_variables(self) -> None:
        facts = _facts(SECTIONS)
        env = {"H": "glob", "G": "plain", "PLATFORM": "x64", "CONFIGURATION": "Debug"}
        jobs = [(job.os, dict(job.env)) for job in facts.of(CiJob)]
        self.assertEqual(
            jobs, [(os, {**env, "A": a}) for os, a in (("linux", "1"), ("windows", "1"), ("windows", "2"))]
        )
        envs = {job.id: job.env for job in facts.of(CiJob)}
        self.assertTrue(all(found.env == envs[found.job] for found in facts.of(Command)))

    def test_for_sections_apply_to_the_jobs_they_name_and_lines_run_in_each_platforms_shell(self) -> None:
        """`for:` applies to the jobs its `only:`/`except:` name (none without a matrix); sh on Linux, cmd on Windows"""
        facts = _facts(SECTIONS)
        commands = [f"{found.job[-2]} {found.origin.at} {found.argv}" for found in facts.of(Command)]
        ps, linux, windows = "('Write-Host', 'p q')", "('echo', 'f g')", """('echo', "'f", "g'")"""
        self.assertEqual(
            commands,
            [
                "0 ('install', 0) ('false',)",
                "0 ('install', 0) ('echo', 'z')",
                "0 ('build_script', 0) ('echo', 'only', 'plain', 'glob', 'Debug')",
                f"0 ('test_script', 2) {ps}",
                f"0 ('on_finish', 0) {linux}",
                *(
                    line
                    for n in "12"
                    for line in (
                        f"{n} ('install', 0) ('false;', 'echo', 'z')",
                        f"{n} ('build_script', 0) ('echo', 'win', '{n}')",
                        f"{n} ('test_script', 2) {ps}",
                        f"{n} ('on_finish', 0) {windows}",
                    )
                ),
            ],
        )

    def test_on_finish_an_allowed_failure_and_sh_without_errexit_cannot_fail_the_build(self) -> None:
        finish, allowed = "in on_finish, whose failure AppVeyor ignores", "allowed to fail (matrix.allow_failures)"
        advice = [found.advisory for found in _facts(SECTIONS).of(Command)]
        self.assertEqual(
            advice,
            ["followed by other commands without set -e", "", "", "", finish, "", "", "", finish, *[allowed] * 4],
        )

    def test_an_ampersand_backgrounds_in_sh_and_runs_in_turn_in_cmd(self) -> None:
        for image, advice in (("Ubuntu", "run in the background"), ("Visual Studio 2019", "")):
            with self.subTest(image=image):
                commands = _facts({"image": image, "install": ["false & echo z"]}).of(Command)
                self.assertEqual(
                    [(found.argv, found.advisory) for found in commands], [(("false",), advice), (("echo", "z"), "")]
                )
