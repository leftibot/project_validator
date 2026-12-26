from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace
from functools import partial
from typing import Any
from unittest import mock

from project_validator import ci, yaml_support
from project_validator.ci import CiAnalysis, _matrix_text, find_ci_files
from project_validator.core import Project
from project_validator.ecosystems.model import setting_pattern, toolchain_patterns
from project_validator.facts import CiJob, Command, Facts, Origin
from project_validator.facts.jobs import Toolchain
from project_validator.facts.testing import TEST
from project_validator.facts.tools import Run, Tool
from project_validator.plugins import discover
from tests.support import CI_FILES, PROJECT_LAYOUTS, ci_jobs, github_job, layout_project, make_context, temp_project


class FindCiFilesTests(unittest.TestCase):
    def test_finds_files_for_every_provider(self) -> None:
        files = {
            ".github/workflows/a.yml": "",
            ".github/workflows/b.yaml": "",
            ".github/workflows/readme.md": "",
            ".gitlab-ci.yml": "",
            "Jenkinsfile": "",
        }
        with temp_project(files) as root:
            found = find_ci_files(Project(root), discover().providers)
        self.assertEqual(
            sorted((f.provider.name, f.path) for f in found),
            [
                ("GitHub Actions", ".github/workflows/a.yml"),
                ("GitHub Actions", ".github/workflows/b.yaml"),
                ("GitLab CI", ".gitlab-ci.yml"),
                ("Jenkins", "Jenkinsfile"),
            ],
        )

    def test_a_jenkinsfile_named_with_a_suffix_is_jenkins_configuration(self) -> None:
        """One pipeline per branch or task, each named after `.`, `_` or `-` (upstream #764: OpenStudio)."""
        named = (
            "Jenkinsfile_develop_code_coverage",
            "Jenkinsfile.release",
            "Jenkinsfile-nightly",
            "Jenkinsfile.ci.groovy",
        )
        others = (
            "Jenkinsfiles",
            "Jenkinsfile_",
            "MyJenkinsfile_a",
            "ci/Jenkinsfile_a",
            "jenkinsfile_a",
            "Jenkinsfile a",
        )
        with temp_project(dict.fromkeys((*named, *others), "")) as root:
            found = find_ci_files(Project(root), discover().providers)
        self.assertEqual(sorted((f.provider.name, f.path) for f in found), sorted(("Jenkins", path) for path in named))

    def test_finds_every_provider_in_every_layout(self) -> None:
        for layout in PROJECT_LAYOUTS:
            for provider, path in CI_FILES.items():
                with layout_project(self, layout, {path: ""}, ci=provider) as root:
                    found = find_ci_files(Project(root), discover().providers)
                    self.assertEqual([(f.provider.name, f.path) for f in found], [(provider, path)])


class HeuristicJobsTests(unittest.TestCase):
    """Configuration that is not parsed: one job per OS it names, judged by the whole file."""

    def test_one_job_per_operating_system(self) -> None:
        jobs = ci_jobs({".drone.yml": "os: [ubuntu-latest, windows-latest]\ncxx: [g++, clang++]\n"})
        self.assertEqual([job.os for job in jobs], ["linux", "windows"])
        self.assertTrue(all(job.compilers == {"gcc", "clang"} and job.heuristic for job in jobs))
        # Any of the file's text, not only what could be a command.
        [job] = ci_jobs({".drone.yml": "os: linux\n# built with clang\n"})
        self.assertEqual(job.compilers, {"clang"})

    def test_the_operating_systems_are_those_the_runners_are_configured_with(self) -> None:
        """Only the keys that configure a runner name its OS; a description, comment or command naming one does not."""
        for path, text, expected in (
            (
                "Jenkinsfile",
                "environment {\n  DIST_IMAGE = 'ubuntu'\n}\nsh 'docker build --label \"desc=on Windows\"'\n",
                ["linux"],
            ),
            ("azure-pipelines.yml", "pool:\n  vmImage: 'windows-latest'\nsteps:\n- script: echo linux\n", ["windows"]),
            (".circleci/config.yml", "jobs:\n  b:\n    macos:\n      xcode: 15.0\n    steps: [run: make]\n", ["macos"]),
            ("appveyor.yml", "image: Visual Studio 2022  # ported from linux\n# os: linux\n", ["windows"]),
            ("Jenkinsfile", "pipeline {\n  agent { label 'windows' }\n}\n", ["windows"]),
            (".drone.yml", "matrix:\n  include:\n    - os: osx\n    - os: linux\n", ["macos", "linux"]),
            # A sequence written at its key's indentation (scalafmt's AppVeyor), and an image behind an anchor (envoy).
            ("appveyor.yml", "image:\n- Visual Studio 2017\nbuild: off\n", ["windows"]),
            (".drone.yml", "build-image: &image\n  envoyproxy/build-ubuntu:f4a8\nsteps: []\n", ["linux"]),
        ):
            with self.subTest(path=path, text=text.splitlines()[0]):
                self.assertEqual(sorted(job.os for job in ci_jobs({path: text})), sorted(expected))

    def test_runner_default_when_no_compiler_is_named(self) -> None:
        [job] = ci_jobs({".drone.yml": "os: osx\n"})
        self.assertEqual((job.compilers, job.default_compiler), (frozenset({"appleclang"}), True))

    def test_words_a_job_prints_name_no_compiler(self) -> None:
        """EnergyPlus's `code_integrity_checks` echoes "Clang Format" (#923); the compiler a command runs counts."""
        [job] = ci_jobs(github_job("ubuntu-latest", 'echo "Clang Format"', "cmake -B build"))
        self.assertEqual((job.compilers, job.default_compiler), (frozenset({"gcc"}), True))
        for printed in ("printf 'gcc %s' x", ": msvc"):
            with self.subTest(printed=printed):
                [job] = ci_jobs(github_job("ubuntu-latest", printed, "cmake -B build"))
                self.assertEqual((job.compilers, job.default_compiler), (frozenset({"gcc"}), True))
        [job] = ci_jobs(github_job("ubuntu-latest", 'echo "Clang Format"', "CC=clang cmake -B build"))
        self.assertEqual(job.compilers, frozenset({"clang"}))

    def test_unknown_operating_system(self) -> None:
        [job] = ci_jobs({".drone.yml": "script: make\n"})
        self.assertEqual((job.os, job.compilers), ("unknown", frozenset()))

    def test_build_types_come_from_the_lines_that_could_be_commands(self) -> None:
        [job] = ci_jobs(
            {".drone.yml": "os: linux\nscript:\n  - cmake -S . -DCMAKE_BUILD_TYPE=Debug\n  - 'cargo test --release'\n"}
        )
        self.assertEqual({configuration.build_type for configuration in job.configurations}, {"debug", "release"})


class CompilerTests(unittest.TestCase):
    def test_a_cmake_generator_names_the_compiler_only_when_the_command_names_none(self) -> None:
        """MinGW Makefiles builds with gcc and Visual Studio with MSVC by default, unless the command names compilers
        (`cl`, Intel's `icx`); a `-T ClangCL` toolset is clang."""
        for line, expected in (
            ('cmake -G "MinGW Makefiles" -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=icx ..', {"msvc", "intel"}),
            ('cmake -G "MinGW Makefiles" ..', {"gcc"}),
            ('cmake -G "Visual Studio 17 2022" -T ClangCL ..', {"clang"}),
            ("cmake -GNinja -DCMAKE_CXX_COMPILER:FILEPATH=icpx ..", {"intel"}),
        ):
            with self.subTest(line=line):
                [job] = ci_jobs(github_job("windows-latest", line))
                self.assertEqual(set(job.compilers), expected)


class BuildingJobsTests(unittest.TestCase):
    """A job counts as a platform the project is built on only when it may build or test it (#489)."""

    # A job that only locks old issues (tmux) was counted as a C linux/gcc build.
    LOCK = (
        "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n  action:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - uses: dessant/lock-threads@89ae32b08ed1a541efecbab17912962a5e38981c # v6\n"
        "        with:\n          issue-inactive-days: '30'\n"
    )

    def test_a_job_that_only_uses_actions_that_run_none_of_the_project_is_no_build(self) -> None:
        files = {**github_job("ubuntu-latest", "make"), ".github/workflows/lock.yml": self.LOCK, "tmux.c": "int x;\n"}
        self.assertEqual([job.name for job in ci_jobs(files)], [".github/workflows/ci.yml: build"])

    def test_a_job_that_runs_a_command_or_an_unread_action_may_build(self) -> None:
        for step in (
            "      - run: make\n",
            "      - uses: someone/builds-it@v1\n",
            "      - uses: github/codeql-action/autobuild@v3\n",
        ):
            with self.subTest(step=step):
                files = {".github/workflows/lock.yml": self.LOCK + step, "tmux.c": "int x;\n"}
                self.assertEqual(len(ci_jobs(files)), 1)

    # cmake_template's auto-clang-format job (#682): it formats the code and commits the changes.
    FORMAT = (
        "jobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - uses: DoozyX/clang-format-lint-action@v0.20\n        with:\n          clangFormatVersion: 19\n"
        "          inplace: True\n      - uses: EndBug/add-and-commit@v9\n"
    )

    def test_a_job_that_only_formats_the_code_is_no_build(self) -> None:
        for workflow in (
            self.FORMAT,
            self.FORMAT.replace(
                "      - uses: DoozyX", "      - run: clang-format --dry-run -Werror a.cpp\n      - uses: DoozyX"
            ),
        ):
            with self.subTest(workflow=workflow):
                files = {".github/workflows/format.yml": workflow, "a.cpp": "int x;\n"}
                self.assertEqual(ci_jobs(files), ())

    def test_a_formatting_job_that_builds_is_a_platform(self) -> None:
        for step in ("      - run: make\n", "      - uses: someone/builds-it@v1\n"):
            with self.subTest(step=step):
                files = {".github/workflows/format.yml": self.FORMAT + step, "a.cpp": "int x;\n"}
                self.assertEqual(len(ci_jobs(files)), 1)

    # compiler-explorer's lint-actions job (#745): it lints the workflows and builds none of the project.
    LINT = (
        "jobs:\n  actionlint:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
        "      - uses: docker://rhysd/actionlint:1.7.12\n"
    )

    def test_a_job_that_only_lints_the_ci_configuration_is_no_build(self) -> None:
        for workflow in (self.LINT, self.LINT + "      - run: zizmor .github\n      - run: clang-format -i a.cpp\n"):
            with self.subTest(workflow=workflow):
                files = {".github/workflows/lint.yml": workflow, "a.cpp": "int x;\n"}
                self.assertEqual(ci_jobs(files), ())

    def test_a_job_that_lints_the_ci_configuration_and_builds_is_a_platform(self) -> None:
        files = {".github/workflows/lint.yml": self.LINT + "      - run: make\n", "a.cpp": "int x;\n"}
        self.assertEqual(len(ci_jobs(files)), 1)

    def test_a_job_that_neither_builds_nor_tests_is_no_platform(self) -> None:
        """OpenStudio's jobs (#773): what a job is known to do decides, not a list of what builds nothing."""
        analysis = ci_jobs({**github_job("ubuntu-latest", "clang-tidy a.cpp"), "a.cpp": "int x;\n"})
        self.assertEqual(analysis, ())
        for steps in (
            ("git diff --name-only | grep -E '[.]cpp$' | xargs clang-format -i", '[ "$(git status -s | wc -l)" = 0 ]'),
            ("sudo apt install cppcheck", "cppcheck --enable=all src 2>&1 | tee cppcheck.txt"),
            ("curl -sL -o r.json https://example.com/r", "jq -r .assets r.json", "sha256sum *.tar.gz"),
            ('aws s3 cp app.tar.gz "s3://bucket/$(basename app.tar.gz)"', "md5sum app.tar.gz"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(ci_jobs({**github_job("ubuntu-latest", *steps), "a.cpp": "int x;\n"}), ())

    # Steps a platform job runs: tests, what is not read, compilers and build tools (#773).
    PLATFORM_STEPS: tuple[tuple[tuple[str, ...], dict[str, str]], ...] = (
        (("python3 tools/build.py",), {}),
        (("python3 tools/build.py",), {"tools/build.py": "print(1)\n"}),
        (("./gone.sh",), {}),
        (("gfortran -c a.f90",), {}),
        # #773: a Windows script run by its bare name or a backslash path, and other build tools.
        (("build.cmd",), {"build.cmd": "@echo off\nmsbuild app.sln\n"}),
        (("xmake && xmake run test",), {}),
        (("premake5 gmake2",), {}),
        (("conan install . --build=missing",), {}),
        (("vcpkg install",), {}),
        (("sbtn test",), {}),
        (("mill app.test",), {}),
        (("scalac A.scala",), {}),
        # A compiler by its versioned or cross-compiling name, and runs that build first.
        (("g++-13 -c a.cpp",), {}),
        (("clang++-18.1 -c a.cpp",), {}),
        (("aarch64-linux-gnu-g++ -c a.cpp",), {}),
        (("x86_64-w64-mingw32-gcc -c a.c",), {}),
        # A hyphenated compiler that is no cross-compiler is built by its whole name.
        (("flang-new -c a.f90",), {}),
        (("cargo run --release",), {}),
        (("cargo check --all-targets",), {}),
        (("go run ./cmd/app",), {}),
        (("dotnet run --project app",), {}),
        (("python -m build",), {}),
    )

    def test_a_job_that_tests_or_runs_what_is_not_read_is_a_platform(self) -> None:
        tests = ci_jobs({**github_job("ubuntu-latest", "ctest --test-dir build"), "a.cpp": "int x;\n"})
        self.assertEqual(len(tests), 1)
        for steps, files in self.PLATFORM_STEPS:
            with self.subTest(steps=steps, files=files):
                self.assertEqual(len(ci_jobs({**github_job("ubuntu-latest", *steps), **files, "a.cpp": "int x;\n"})), 1)
        # PowerShell, the default shell of a Windows job, runs a script by a backslash path.
        windows = {**github_job("windows-latest", ".\\build.ps1"), "build.ps1": "dotnet build\n", "a.cpp": "int x;\n"}
        self.assertEqual(len(ci_jobs(windows)), 1)

    # ChaiScript's publishing job (#724): it downloads what another job built and publishes it.
    PUBLISH = (
        "jobs:\n  publish:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/download-artifact@v4\n"
        "        with:\n          name: web\n          path: artifacts\n      - run: |\n"
        "          find artifacts -type f -name 'app.js' -exec cp {} . \\;\n"
        "          gh release delete latest -y 2>/dev/null || true\n          gh release create latest app.js\n"
        "          echo published\n"
    )

    def test_a_job_that_only_handles_files_and_publishes_is_no_build(self) -> None:
        files = {".github/workflows/publish.yml": self.PUBLISH, "a.cpp": "int x;\n"}
        self.assertEqual(ci_jobs(files), ())

    def test_a_job_that_only_prints_is_left_to_the_placeholder_rule(self) -> None:
        files = {**github_job("ubuntu-latest", "echo built || true"), "a.cpp": "int x;\n"}
        self.assertEqual(len(ci_jobs(files)), 1)

    def test_a_publishing_job_that_runs_anything_else_may_build(self) -> None:
        for step in (
            "      - run: make\n",
            "      - run: ./publish.sh\n",
            "      - run: find . -name '*.cpp' -exec g++ -c {} \\;\n",
            "      - uses: someone/builds-it@v1\n",
        ):
            with self.subTest(step=step):
                files = {".github/workflows/publish.yml": self.PUBLISH + step, "a.cpp": "int x;\n"}
                self.assertEqual(len(ci_jobs(files)), 1)

    def test_a_test_tool_is_known_by_its_claim_on_the_project_s_facts(self) -> None:
        seen: list[object] = []

        def claims(_command: Command, facts: Facts) -> Run | None:
            seen.append(facts)
            return Run(provides={})

        tester = Tool(name="t", languages=frozenset(), can={TEST: {}}, claims=claims)
        files = {**github_job("ubuntu-latest", "t"), "a.cpp": "int x;\n"}
        with mock.patch.object(ci, "known_tools", return_value=(tester,)):
            self.assertEqual(len(ci_jobs(files)), 1)  # `t` is this tool's test run
        self.assertTrue(seen)
        self.assertTrue(all(isinstance(facts, Facts) for facts in seen))


class JobFactsTests(unittest.TestCase):
    def test_a_toolchain_the_project_pins_is_the_job_s(self) -> None:
        files = {
            **github_job("ubuntu-latest", "cargo build"),
            "Cargo.toml": "[package]\nname='a'\n",
            "rust-toolchain.toml": '[toolchain]\nchannel = "1.80"\n',
        }
        [job] = ci_jobs(files)
        self.assertEqual(job.toolchains, frozenset({Toolchain(language="Rust", version="1.80")}))

    def test_a_file_s_name_is_no_setting_that_gives_a_version(self) -> None:
        """compiler-explorer's find-node (#748): `.node-version` ends one command and `$1` starts the next."""
        projects = {
            ".node-version": {"package.json": "{}"},
            ".python-version": {"pyproject.toml": "[project]\nname='a'\n"},
            ".java-version": {"pom.xml": "<project/>\n"},
            ".xcode-version": {"Package.swift": "// swift-tools-version:5.9\n"},
        }
        for name, project in projects.items():
            for script in (f'MIN="$(sed q "$ROOT/{name}")"\n"$1" --version', f'test "$(cat {name})" = 3'):
                with self.subTest(script=script):
                    [job] = ci_jobs({**github_job("ubuntu-latest", script, "make"), **project})
                    self.assertEqual(job.toolchains, frozenset())

    def test_a_setting_gives_its_version_on_its_own_line(self) -> None:
        for setting in ("node-version", "python-version", "java-version", "xcode-version"):
            with self.subTest(setting=setting):
                others = (f"echo {setting}\n3 --version", f"tool --my{setting} 3", f"tool --{setting}s 3")
                for line in (*others, f"tool --{setting}3"):
                    [other] = ci_jobs(github_job("ubuntu-latest", line, "make"))
                    self.assertEqual(other.toolchains, frozenset(), line)
                [beside] = ci_jobs(github_job("ubuntu-latest", f"tool --{setting} 3", "make"))
                self.assertEqual({toolchain.version for toolchain in beside.toolchains}, {"3"})

    def test_toolchain_patterns_keep_what_they_are_given(self) -> None:
        """Asked of patterns made here: each ecosystem makes its own once, when it is loaded."""
        label, pin = (re.compile("arm"), "arm64"), ("widget-toolchain", re.compile(r"channel = (\S+)"))
        step = ("widget/setup", lambda inputs: inputs.get("version"))
        patterns = toolchain_patterns(
            "Widget",
            programs=("widget", ("widget", "run")),
            directories=("~/.widget",),
            labelled=[label],
            steps=[step],
            pinned_by=[pin],
        )
        kept = (patterns.language, patterns.programs, patterns.directories)
        self.assertEqual(kept, ("Widget", (("widget",), ("widget", "run")), ("~/.widget",)))
        self.assertEqual((patterns.labelled, patterns.steps, patterns.pinned_by), ((label,), (step,), (pin,)))

    def test_a_setting_s_pattern_as_it_is_made(self) -> None:
        """Asked of patterns made here: each ecosystem makes its own once, when it is loaded. A setup input also
        takes no ref (`@3`) or range (`>=3`) for a version."""
        setting = re.compile(setting_pattern("widget-version", r"(\d+)"))
        [by_input] = toolchain_patterns("Widget", version=r"(\d+)", inputs=("widget-version",)).versions
        texts = {
            "widget-version: 3": ("3", "3"),
            "--widget-version=3": ("3", "3"),
            "widget-version@3": ("3", None),
            "widget-version >=3": ("3", None),
            "widget-version\n3": (None, None),
            ".widget-version 3": (None, None),
            "mywidget-version 3": (None, None),
            "widget-version3": (None, None),
        }
        for text, versions in texts.items():
            with self.subTest(text=text):
                found = (setting.search(text), by_input.search(text))
                self.assertEqual(tuple(match.group(1) if match else None for match in found), versions)

    def test_a_range_or_a_ref_after_a_setup_input_is_no_version(self) -> None:
        for line in ("tool --python-version '>=3'", "tool x/python-version@3", "tool python-version/3"):
            with self.subTest(line=line):
                [job] = ci_jobs(github_job("ubuntu-latest", line, "make"))
                self.assertEqual(job.toolchains, frozenset())

    def test_the_runner_s_compiler_is_taken_only_in_a_project_that_compiles(self) -> None:
        [python] = ci_jobs({**github_job("ubuntu-latest", "./run.sh"), "pyproject.toml": "[project]\nname='a'\n"})
        self.assertEqual((python.compilers, python.default_compiler), (frozenset(), False))
        [c] = ci_jobs({**github_job("ubuntu-latest", "./run.sh"), "a.c": "int x;\n"})
        self.assertEqual((c.compilers, c.default_compiler), (frozenset({"gcc"}), True))


# A workflow whose jobs say each thing a job fact holds.
JOBS = {
    "build": {
        "name": "Build ${{ matrix.compiler }}",
        "runs-on": "${{ matrix.os }}",
        "strategy": {
            "matrix": {"os": ["ubuntu-24.04-arm"], "compiler": ["gcc"], "jobs": [4], "flags": [{"lto": True}]}
        },
        "container": {"image": "ghcr.io/acme/build:${{ matrix.compiler }}"},
        "services": {"db": {"image": "postgres:16"}, "cache": "redis:7", "ports": {"ports": ["1:1"]}},
        "env": {"CC": "${{ matrix.compiler }}", "LEVEL": "${{ env.MODE }}-${{ matrix.jobs }}"},
        "steps": [{"uses": "actions/checkout@v4"}, {"run": "make"}],
    },
    "image": {"runs-on": "macos-14", "container": "alpine:3", "steps": [{"run": "make"}]},
    "computed": {
        "runs-on": "ubuntu-latest",
        "strategy": {"matrix": "${{ fromJSON(needs.plan.outputs.matrix) }}"},
        "steps": [{"run": "make"}],
    },
    "vm": {"runs-on": "ubuntu-latest", "steps": [{"uses": "vmactions/freebsd-vm@v1", "with": {"run": "make"}}]},
    "others": {
        "runs-on": "ubuntu-latest",
        "steps": [{"uses": "actions/checkout@v4", "with": {"repository": "octo/infra"}}, {"run": "make"}],
    },
    "labels": {
        "runs-on": ["self-hosted", "linux", "ARM64"],
        "strategy": {"matrix": {"compiler": ["clang"]}},
        "steps": [{"run": "make"}],
    },
    "call": {"uses": "./.github/workflows/called.yml", "with": {"runner": "ubuntu-24.04-arm"}},
}
CALLED = {
    "on": {"workflow_call": {"inputs": {"runner": {"type": "string"}}}},
    "jobs": {"inner": {"runs-on": "${{ inputs.runner }}", "steps": [{"run": "make"}]}},
}


class GitHubJobFactTests(unittest.TestCase):
    """The job fact of a GitHub Actions job, field by field."""

    def _jobs(self) -> dict[str, CiJob]:
        workflow = {"on": "push", "env": {"MODE": "ci"}, "jobs": JOBS}
        files = {".github/workflows/ci.yml": json.dumps(workflow), ".github/workflows/called.yml": json.dumps(CALLED)}
        with temp_project({**files, "a.c": "int x;\n"}) as root:
            found = make_context(root).facts.of(CiJob)
        # Where in the file a job is written is not asked here.
        return {job.id.rpartition(":")[2]: replace(job, origin=replace(job.origin, span=None)) for job in found}

    def _expected(self, key: str, **fields: object) -> CiJob:
        """The fact of the job `key` of an x64 Linux runner, but for `fields`."""
        path = ".github/workflows/ci.yml"
        given: dict[str, Any] = {"name": key, "os": "linux", "arch": "x64", "env": {"MODE": "ci"}, **fields}
        return CiJob(origin=Origin(path=path, at=("jobs", key)), id=f"{path}:{key}", provider="GitHub Actions", **given)

    def test_a_job_s_matrix_container_services_and_environment(self) -> None:
        expected = self._expected(
            "build",
            name="Build gcc",
            arch="arm64",
            matrix={"os": "ubuntu-24.04-arm", "compiler": "gcc", "jobs": "4", "flags": '{"lto": true}'},
            image="ghcr.io/acme/build:gcc",
            services=("postgres:16", "redis:7"),
            env={"MODE": "ci", "CC": "gcc", "LEVEL": "ci-4"},
        )
        self.assertEqual(self._jobs()["build"], expected)

    def test_a_container_named_alone_is_the_image(self) -> None:
        self.assertEqual(self._jobs()["image"], self._expected("image", arch="arm64", image="alpine:3"))

    def test_a_matrix_an_expression_computes_is_said_in_the_name(self) -> None:
        expected = self._expected("computed", name="computed (matrix computed by an expression)")
        self.assertEqual(self._jobs()["computed"], expected)

    def test_a_virtual_machine_step_gives_the_os(self) -> None:
        self.assertEqual(self._jobs()["vm"], self._expected("vm", os="freebsd"))

    def test_a_matrix_job_with_no_expression_in_its_name_is_named_with_its_values(self) -> None:
        expected = self._expected("labels", name="labels (clang)", arch="arm64", matrix={"compiler": "clang"})
        self.assertEqual(self._jobs()["labels"], expected)

    def test_a_called_workflow_s_job_runs_where_its_inputs_say(self) -> None:
        path, called = ".github/workflows/ci.yml", ".github/workflows/called.yml"
        expected = CiJob(
            origin=Origin(path=called, at=("jobs", "inner")),
            id=f"{path}:call → {called}:inner",
            provider="GitHub Actions",
            name="inner",
            os="linux",
            arch="arm64",
        )
        self.assertEqual(self._jobs()["inner"], expected)

    def test_a_job_with_only_other_repositories_builds_nothing(self) -> None:
        self.assertEqual(self._jobs()["others"], self._expected("others", builds=False))
        self.assertIs(self._jobs()["build"].builds, True)


WORKFLOW = {".github/workflows/ci.yml": "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps: []\n"}


class ParseJobsTests(unittest.TestCase):
    def _parse(self, files: dict[str, str]) -> CiAnalysis:
        with temp_project(files) as root:
            return make_context(root).ci_analysis

    def test_structured_parsing_has_no_notes(self) -> None:
        analysis = self._parse(WORKFLOW)
        self.assertEqual(analysis.notes, ())
        self.assertEqual([job.name for job in analysis.jobs], [".github/workflows/ci.yml: a"])

    def test_missing_pyyaml_is_reported(self) -> None:
        with mock.patch.object(yaml_support, "_yaml", None):
            analysis = self._parse(WORKFLOW)
        self.assertIn(yaml_support.MISSING_MESSAGE, analysis.notes[0])

    def test_invalid_yaml_is_scanned_heuristically(self) -> None:
        analysis = self._parse({".gitlab-ci.yml": "a: [unclosed\n"})
        self.assertIn("invalid YAML", analysis.notes[0])

    def test_unstructured_providers_are_noted(self) -> None:
        analysis = self._parse({".drone.yml": "os: linux\ncompiler: gcc\n"})
        self.assertEqual(analysis.notes, (".drone.yml: Drone is scanned heuristically",))


class MatrixToolchainTests(unittest.TestCase):
    def test_matrix_values_that_are_objects_are_read_as_written(self) -> None:
        self.assertEqual(
            _matrix_text({"versions": '{"ghc": "9.6"}', "os": "ubuntu"}), '{"versions": {"ghc": "9.6"}, "os": "ubuntu"}'
        )
        self.assertEqual(_matrix_text({"odd": "{not json"}), '{"odd": "{not json"}')


class CargoProfileTests(unittest.TestCase):
    def test_a_custom_profile_builds_what_it_inherits(self) -> None:
        from project_validator.ecosystems.rust import cargo_profile_build_types
        from tests.support import command

        manifest = (
            '[profile.fast]\ninherits = "release"\n[profile.slow]\ninherits = "dev"\n'
            '[profile.loop]\ninherits = "loop"\n[profile.none]\nlto = true\n'
        )
        cases = {
            "cargo build --profile fast": manifest,
            "cargo test --profile slow": manifest,
            "cargo build --profile loop": manifest,
            "cargo build --profile none": manifest,
            "cargo build --profile fast ": "[profile",
            "cargo build": manifest,
            "cargo fmt --profile fast": manifest,
        }
        expected = [{"release"}, {"debug"}, set(), set(), set(), set(), set()]
        for (line, text), wanted in zip(cases.items(), expected, strict=True):
            with self.subTest(line=line):
                found = cargo_profile_build_types(command(line), partial(_same, text))
                self.assertEqual(found, frozenset(wanted))
        self.assertEqual(
            cargo_profile_build_types(command("cargo build --profile fast"), lambda _path: None), frozenset()
        )


def _same(text: str, _path: str) -> str | None:
    return text
