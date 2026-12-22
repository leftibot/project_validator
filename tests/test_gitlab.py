from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.build_configurations import BuildConfiguration
from project_validator.ci.gitlab import expand_parallel
from project_validator.facts import CiJob, Command, Unknown
from project_validator.facts.jobs import Job
from tests.support import ci_jobs, make_context, temp_project


class PlacedTests(unittest.TestCase):
    def test_ci_facts_are_placed_where_the_yaml_has_them_in_each_file(self) -> None:
        files = {
            ".gitlab-ci.yml": "include: ci/lint.yml\n.base: &base\n  script:\n    - make\ntest:\n  <<: *base\n",
            "ci/lint.yml": "lint:\n  script:\n    - ruff check .\n",
            ".github/workflows/ci.yml": "on: push\njobs:\n  t:\n    runs-on: x\n    steps:\n      - run: ctest\n",
        }
        with temp_project(files) as root:
            commands = {command.argv: str(command.origin) for command in make_context(root).facts.of(Command)}
        self.assertEqual(commands[("ctest",)], ".github/workflows/ci.yml:6:9 (jobs.t.steps[0].run)")
        self.assertEqual(commands[("ruff", "check", ".")], "ci/lint.yml:3:7 (lint.script[0])")
        self.assertEqual(commands[("make",)], ".gitlab-ci.yml:4:7 (test.script[0])")


class ExpandParallelTests(unittest.TestCase):
    def test_without_matrix_runs_once(self) -> None:
        self.assertEqual(expand_parallel(None), [{}])
        self.assertEqual(expand_parallel(3), [{}])

    def test_each_entry_expands_independently(self) -> None:
        parallel = {"matrix": [{"CC": ["gcc", "clang"], "BUILD": "Debug"}, {"CC": "icx"}]}
        self.assertEqual(
            expand_parallel(parallel),
            [{"CC": "gcc", "BUILD": "Debug"}, {"CC": "clang", "BUILD": "Debug"}, {"CC": "icx"}],
        )


def parse_pipeline(pipeline: object) -> tuple[Job, ...]:
    return ci_jobs({".gitlab-ci.yml": json.dumps(pipeline)})


class PipelineJobTests(unittest.TestCase):
    def test_parses_jobs_and_skips_hidden_trigger_and_reserved_keys(self) -> None:
        pipeline = {
            "stages": ["test"],
            "image": "gcc:14",
            ".template": {"script": ["clang"]},
            "downstream": {"trigger": "other/project"},
            "linux": {"script": ["ctest"]},
            "windows": {"tags": ["saas-windows-medium-amd64"], "script": ["cmake -G 'Visual Studio 17 2022'"]},
        }
        linux, windows = parse_pipeline(pipeline)
        self.assertEqual((linux.os, linux.compilers), ("linux", frozenset({"gcc"})))
        self.assertEqual((windows.os, windows.compilers), ("windows", frozenset({"msvc"})))

    def test_matrix_variables_are_substituted(self) -> None:
        pipeline = {
            "build": {
                "image": "$IMAGE",
                "parallel": {"matrix": [{"IMAGE": ["gcc:14", "silkeh/clang:18"]}]},
                "script": ["make"],
            }
        }
        jobs = parse_pipeline(pipeline)
        self.assertEqual([job.compilers for job in jobs], [frozenset({"gcc"}), frozenset({"clang"})])

    def test_a_brace_after_a_variable_is_text_not_part_of_the_reference(self) -> None:
        """`$CC}` is the value of CC and a `}`, as the shell reads it; `${CC` refers to nothing."""
        pipeline = {
            "build": {"parallel": {"matrix": [{"CC": "gcc"}]}, "script": ["echo $CC} ${CC"]},
        }
        with temp_project({".gitlab-ci.yml": json.dumps(pipeline)}) as root:
            lines = [command.line for command in make_context(root).facts.of(Command)]
        self.assertEqual(lines, ["echo gcc} ${CC"])

    def test_a_variable_naming_another_jobs_image_says_nothing_of_this_ones_compiler(self) -> None:
        """A global image variable used by one job does not make every job a gcc job (glib, #228)."""
        pipeline = {
            "variables": {"MINGW_IMAGE": "registry.gitlab.gnome.org/gnome/glib/mingw:v41.4"},
            "cross-mingw64": {"image": "${MINGW_IMAGE}", "script": ["meson setup _build"]},
            "macos-arm64": {"tags": ["macos", "arm64"], "script": ["meson setup _build"]},
            "vs2019-x64": {"tags": ["win32-ps"], "script": [".gitlab-ci/test-msvc.bat"]},
        }
        mingw, macos, msvc = parse_pipeline(pipeline)
        self.assertEqual(mingw.compilers, frozenset({"gcc"}))
        self.assertEqual((macos.os, macos.compilers), ("macos", frozenset({"appleclang"})))
        self.assertEqual(msvc.compilers, frozenset({"msvc"}))

    def test_untagged_jobs_without_compilers_use_the_linux_default(self) -> None:
        [job] = parse_pipeline({"test": {"script": ["make test"]}})
        self.assertEqual((job.os, job.compilers, job.default_compiler), ("linux", frozenset({"gcc"}), True))

    def test_build_configurations_come_from_matrix_variables(self) -> None:
        pipeline = {
            "build": {
                "parallel": {"matrix": [{"BUILD_TYPE": ["Debug", "Release"], "SANITIZE": ["address", "none"]}]},
                "script": ["cmake -DCMAKE_BUILD_TYPE=$BUILD_TYPE -DSANITIZER=$SANITIZE"],
            }
        }
        self.assertEqual(
            {configuration for job in parse_pipeline(pipeline) for configuration in job.configurations},
            {
                BuildConfiguration(build_type=build_type, sanitizers=sanitizers)
                for build_type in ("debug", "release")
                for sanitizers in ((), ("address",))
            },
        )


class ServiceTests(unittest.TestCase):
    def test_services_are_the_jobs_service_containers(self) -> None:
        pipeline = {
            "default": {"services": ["redis:7"]},
            "test": {
                "image": "python:3.12",
                "services": ["postgres:$PG", {"name": "mysql:8.4", "alias": "db"}, 3],
                "parallel": {"matrix": [{"PG": ["16", "17"]}]},
                "script": ["pytest"],
            },
            "lint": {"script": ["ruff check ."]},
        }
        jobs = {job.name.rpartition(": ")[2]: sorted(job.services) for job in parse_pipeline(pipeline)}
        self.assertEqual(jobs["test (16)"], ["mysql:8.4", "postgres:16"])
        self.assertEqual(jobs["test (17)"], ["mysql:8.4", "postgres:17"])
        self.assertEqual(jobs["lint"], ["redis:7"])


class AllowFailureTests(unittest.TestCase):
    """A job with `allow_failure: true` cannot fail the pipeline: its commands are advisory."""

    def _advisory(self, job: Mapping[str, object]) -> list[str]:
        with temp_project({".gitlab-ci.yml": json.dumps({"check": job})}) as root:
            return [command.advisory for command in make_context(root).facts.of(Command) if not command.via]

    def test_allow_failure_true_is_advisory(self) -> None:
        self.assertEqual(self._advisory({"script": ["ruff check ."], "allow_failure": True}), ["allow_failure"])

    def test_allow_failure_on_some_exit_codes_is_still_a_gate(self) -> None:
        job = {"script": ["ruff check ."], "allow_failure": {"exit_codes": [137]}}
        self.assertEqual(self._advisory(job), [""])

    def test_a_job_without_allow_failure_is_a_gate(self) -> None:
        self.assertEqual(self._advisory({"script": ["ruff check ."]}), [""])


class PipelineFactsTests(unittest.TestCase):
    def test_each_job_is_placed_in_the_file_that_defines_it(self) -> None:
        """An included job in its file; a job whose template is missing is unknown, and the next is still read;
        `default:` resolves its references; tags that YAML reads as a date still read."""
        main = (
            "include: ci/lint.yml\n.base:\n  image: gcc:14\ndefault:\n  image: !reference [.base, image]\n"
            "bad:\n  extends: .missing\n  script: [make]\ntest:\n  tags: [2024-01-01]\n  script: [make]\n"
        )
        files = {".gitlab-ci.yml": main, "ci/lint.yml": "lint:\n  script:\n    - ruff check .\n"}
        with temp_project(files) as root:
            facts = make_context(root).facts
        self.assertEqual(
            [(job.id, job.origin.path, job.origin.at, job.image) for job in facts.of(CiJob)],
            [
                ("ci/lint.yml:lint", "ci/lint.yml", ("lint",), "gcc:14"),
                (".gitlab-ci.yml:test", ".gitlab-ci.yml", ("test",), "gcc:14"),
            ],
        )
        unknowns = [(found.subject, found.origin.path, found.origin.at) for found in facts.of(Unknown)]
        self.assertIn(("job bad", ".gitlab-ci.yml", ("bad",)), unknowns)

    def test_a_matrix_job_s_runner_name_and_variables(self) -> None:
        """Each combination's tags pick its runner; one its rules never run is left out, not the rest."""
        runners = ["saas-linux-small-amd64", "saas-windows-medium-amd64"]
        job = {
            "tags": ["$RUNNER"],
            "parallel": {"matrix": [{"RUNNER": runners, "CC": "gcc"}]},
            "rules": [{"if": f'$RUNNER == "{runners[0]}"', "when": "never"}, {"when": "on_success"}],
            "script": ["make"],
        }
        with temp_project({".gitlab-ci.yml": json.dumps({"build": job})}) as root:
            jobs = make_context(root).facts.of(CiJob)
        self.assertEqual(
            [(found.id, found.name, found.os, found.matrix) for found in jobs],
            [
                (
                    ".gitlab-ci.yml:build[1]",
                    f"build ({runners[1]}, gcc)",
                    "windows",
                    {"RUNNER": runners[1], "CC": "gcc"},
                )
            ],
        )


class WorkflowRulesTests(unittest.TestCase):
    def test_a_pipeline_its_workflow_rules_run_only_on_a_schedule_runs_after_merge(self) -> None:
        """`workflow: rules:` limit every job (#807)."""
        rules = [{"if": '$CI_PIPELINE_SOURCE == "schedule"'}]
        pipeline = {"workflow": {"rules": rules}, "check": {"script": ["ruff check ."]}}
        with temp_project({".gitlab-ci.yml": json.dumps(pipeline)}) as root:
            found = [command.advisory for command in make_context(root).facts.of(Command)]
        self.assertEqual(found, ["it runs only after merge (on: schedule)"])
