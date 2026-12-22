"""Google Cloud Build: a build config is read as one job of steps, each run in its builder's image (upstream #223)."""

from __future__ import annotations

import unittest

from project_validator.facts import CiConfiguration, CiJob, Command, Facts
from tests.support import config_facts


def _facts(build: object, path: str = "cloudbuild.yaml") -> Facts:
    return config_facts(path, build)


class CloudBuildTests(unittest.TestCase):
    def test_the_toolkits_build_configs_are_found_and_their_steps_read(self) -> None:
        """A step runs its `args` with `bash -c` or its builder's tool, in its `dir`."""
        build = {
            "steps": [
                {
                    "id": "init",
                    "name": "gcr.io/cloud-foundation-cicd/$_DEVELOPER_TOOLS:$_DEVELOPER_TOOLS_VERSION",
                    "args": ["/bin/bash", "-c", "cft test run all --stage init --verbose"],
                },
                {"name": "gcr.io/cloud-builders/go:1.22", "args": ["test", "./..."], "dir": "test/integration"},
            ],
            "substitutions": {
                "_DEVELOPER_TOOLS": "cft/developer-tools",
                "_DEVELOPER_TOOLS_VERSION": "1.28",
            },
        }
        facts = _facts(build, "build/int.cloudbuild.yaml")
        self.assertEqual([fact.provider for fact in facts.of(CiConfiguration)], ["Google Cloud Build"])
        [job] = facts.of(CiJob)
        self.assertEqual((job.os, job.name), ("linux", "build/int.cloudbuild.yaml"))
        found = [(command.argv, command.directory) for command in facts.of(Command)]
        self.assertIn((("cft", "test", "run", "all", "--stage", "init", "--verbose"), None), found)
        self.assertIn((("go", "test", "./..."), "test/integration"), found)

    def test_its_trigger_is_set_outside_the_repository(self) -> None:
        """Whether a step runs before merge depends on a trigger in Google Cloud (rule 5): each command requires it."""
        facts = _facts({"steps": [{"name": "gcr.io/cloud-builders/go", "args": ["vet", "./..."]}]})
        self.assertEqual(
            [command.requires for command in facts.of(Command)],
            ["the Google Cloud Build trigger set outside the repository runs it before merge"],
        )

    def test_an_entrypoint_a_script_substitutions_and_allowed_failures(self) -> None:
        build = {
            "substitutions": {"_TARGET": "//..."},
            "steps": [
                {
                    "name": "gcr.io/bazel-public/bazel",
                    "entrypoint": "bazel",
                    "args": ["test", "$_TARGET", "--config=$$CONFIG"],
                },
                {"name": "python:3.12", "script": "#!/usr/bin/env bash\npip install -r requirements.txt\npytest\n"},
                {"name": "ubuntu", "args": ["./lint.sh"], "allowFailure": True, "env": ["STRICT=1"]},
            ],
        }
        commands = _facts(build).of(Command)
        self.assertEqual(
            [(command.argv, command.advisory) for command in commands],
            [
                (("bazel", "test", "//...", "--config=$CONFIG"), ""),
                # No `set -e`: only the last command's failure fails the step.
                (("pip", "install", "-r", "requirements.txt"), "followed by other commands without set -e"),
                (("pytest",), ""),
                (("./lint.sh",), "allowFailure"),
            ],
        )
        self.assertEqual(commands[-1].env, {"STRICT": "1"})

    def test_configs_elsewhere_are_not_ci(self) -> None:
        self.assertEqual(_facts({"steps": []}, "deploy/x.cloudbuild.yaml").of(CiConfiguration), ())

    def test_a_document_that_is_not_a_mapping_has_no_jobs(self) -> None:  # duplicate: ok
        self.assertEqual(_facts(["a"]).of(CiJob), ())


class SubstitutionTests(unittest.TestCase):
    def test_an_entrypoint_and_env_lines_are_substituted_and_an_env_value_may_hold_an_equals_sign(self) -> None:
        step = {"name": "gcr.io/x", "entrypoint": "${_TOOL}", "args": ["all"], "env": ["A=x=$_V", "B"]}
        facts = _facts({"substitutions": {"_TOOL": "make", "_V": "2"}, "steps": [step]})
        self.assertEqual(
            [(found.argv, dict(found.env)) for found in facts.of(Command)], [(("make", "all"), {"A": "x=2"})]
        )

    def test_a_step_without_a_named_builder_runs_its_args(self) -> None:
        facts = _facts({"steps": [{"args": ["echo", "x"]}, {"name": 5, "args": ["y"]}]})
        self.assertEqual([found.argv for found in facts.of(Command)], [("echo", "x"), ("y",)])
