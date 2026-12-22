"""CircleCI: `.circleci/config.yml` read as the jobs its workflows run and their steps' commands (upstream #223)."""

from __future__ import annotations

import json
import unittest

from project_validator.facts import CiJob, Command, Facts, Unknown
from tests.support import argvs, ci_jobs, config_facts

CONFIG = ".circleci/config.yml"


def _facts(config: object, **files: str) -> Facts:
    return config_facts(CONFIG, config, **files)


# `matrix: parameters: version: [...]` with the version in the job's image.
JDK_MATRIX = {
    "version": 2.1,
    "jobs": {
        "build": {
            "parameters": {"version": {"type": "string", "default": "17.0"}},
            "docker": [{"image": "cimg/openjdk:<<parameters.version>>"}],
            "steps": [{"run": "mvn verify -Djdk=<< parameters.version >>"}],
        }
    },
    "workflows": {
        "ci": {
            "jobs": [
                {"build": {"matrix": {"parameters": {"version": ["8.0", "11.0", "21.0"]}}}},
                {"build": {"name": "default-jdk"}},
            ]
        }
    },
}


# `when` and `unless` steps, each running a command named for its case; `tool` is "ruff", `strict` is false.
CONDITIONS: list[tuple[str, object, str]] = [
    ("when", {"equal": ["ruff", "<< parameters.tool >>"]}, "ruff"),
    ("when", {"equal": ["mypy", "<< parameters.tool >>"]}, "mypy"),
    ("unless", "<< parameters.strict >>", "lax"),
    ("when", "<< parameters.strict >>", "strict"),
    ("when", {"or": [False, {"not": None}]}, "or"),
    ("when", {"and": [True, 0]}, "and"),
    ("when", {"and": [True, "<< pipeline.git.branch >>"]}, "branch"),
    ("unless", {"not": {"or": [""]}}, "not"),
    ("when", {"matches": {"pattern": "^main$", "value": "main"}}, "re"),
    ("when", {"equal": ["a", "<< pipeline.git.tag >>"]}, "tag"),
    ("when", {"or": ["<< pipeline.git.tag >>", ""]}, "tagged"),
    ("when", [False], "list"),
    ("when", {"equal": [1, 2], "not": True}, "two"),
]


class CircleCiJobTests(unittest.TestCase):
    def test_the_jobs_workflows_run_and_the_commands_of_their_run_steps(self) -> None:
        """`run:` is a line or a mapping with `command:`; built-in steps and jobs no workflow runs run nothing."""
        config = {
            "version": 2.1,
            "jobs": {
                "test": {
                    "docker": [{"image": "haskell:9.10"}],
                    "environment": {"MODE": "ci"},
                    "steps": [
                        "checkout",
                        {"run": "cabal build all"},
                        {"run": {"name": "Test", "command": "cabal test all\nscript/analysis-test"}},
                        {"store_test_results": {"path": "out"}},
                    ],
                },
                "unused": {"docker": [{"image": "x"}], "steps": [{"run": "make never"}]},
            },
            "workflows": {"ci": {"jobs": ["test"]}},
        }
        facts = _facts(config)
        [job] = facts.of(CiJob)
        self.assertEqual((job.name, job.os, job.image, job.env), ("test", "linux", "haskell:9.10", {"MODE": "ci"}))
        self.assertEqual(argvs(facts), [("cabal", "build", "all"), ("cabal", "test", "all"), ("script/analysis-test",)])
        self.assertFalse([unknown for unknown in facts.of(Unknown) if "heuristically" in unknown.reason])

    def test_a_config_without_workflows_runs_each_job(self) -> None:
        config = {"version": 2, "jobs": {"build": {"docker": [{"image": "gcc:14"}], "steps": [{"run": "make"}]}}}
        self.assertEqual(argvs(_facts(config)), [("make",)])

    def test_the_images_after_the_first_are_the_jobs_services(self) -> None:
        """The first image runs the steps; later ones (a database) run beside it."""
        config = {
            "jobs": {
                "integration": {
                    "docker": [{"image": "cimg/python:3.13.7"}, {"image": "cimg/postgres:17.5"}],
                    "steps": [{"run": "./run_test.sh postgres"}],
                }
            }
        }
        [job] = _facts(config).of(CiJob)
        self.assertEqual((job.image, job.services), ("cimg/python:3.13.7", ("cimg/postgres:17.5",)))

    def test_a_matrix_makes_a_job_of_each_combination_of_its_parameters(self) -> None:
        """A matrix job runs once per version (see JDK_MATRIX)."""
        facts = _facts(JDK_MATRIX)
        self.assertEqual(
            sorted((job.name, job.image) for job in facts.of(CiJob)),
            [
                ("build-11.0", "cimg/openjdk:11.0"),
                ("build-21.0", "cimg/openjdk:21.0"),
                ("build-8.0", "cimg/openjdk:8.0"),
                ("default-jdk", "cimg/openjdk:17.0"),
            ],
        )
        self.assertIn(("mvn", "verify", "-Djdk=21.0"), argvs(facts))
        files = {CONFIG: json.dumps(JDK_MATRIX), "pom.xml": "<project/>\n"}
        versions = sorted(toolchain.version for job in ci_jobs(files) for toolchain in job.toolchains)
        self.assertEqual(versions, ["11.0", "17.0", "21.0", "8.0"])

    def test_the_runner_is_the_docker_machine_or_macos_executor(self) -> None:
        config = {
            "executors": {"win": {"machine": {"image": "windows-server-2022-gui:current"}}},
            "jobs": {
                "linux": {"machine": {"image": "ubuntu-2204:current"}, "steps": [{"run": "make"}]},
                "mac": {"macos": {"xcode": "15.4.0"}, "steps": [{"run": "make"}]},
                "windows": {"executor": "win", "steps": [{"run": "make"}]},
                "named": {"executor": {"name": "win"}, "steps": [{"run": "make"}]},
                "orb": {"executor": "other/default", "steps": [{"run": "make"}]},
            },
        }
        self.assertEqual(
            {job.name: job.os for job in _facts(config).of(CiJob)},
            {"linux": "linux", "mac": "macos", "windows": "windows", "named": "windows", "orb": "unknown"},
        )

    def test_an_executor_takes_the_parameters_a_job_gives_it(self) -> None:
        """An executor given a parameterised version runs its image at that version."""
        config = {
            "executors": {
                "openjdk": {
                    "parameters": {"version": {"type": "string", "default": "17.0"}},
                    "docker": [{"image": "cimg/openjdk:<<parameters.version>>"}],
                }
            },
            "jobs": {
                "test-only": {
                    "parameters": {"version": {"type": "string", "default": "17.0"}},
                    "executor": {"name": "openjdk", "version": "<<parameters.version>>"},
                    "steps": [{"run": "mvn test"}],
                },
                "default": {"executor": "openjdk", "steps": [{"run": "mvn test"}]},
            },
            "workflows": {
                "w": {"jobs": [{"test-only": {"matrix": {"parameters": {"version": ["8.0", "21.0"]}}}}, "default"]}
            },
        }
        images = sorted(job.image or "" for job in _facts(config).of(CiJob))
        self.assertEqual(images, ["cimg/openjdk:17.0", "cimg/openjdk:21.0", "cimg/openjdk:8.0"])

    def test_the_configs_commands_are_expanded_and_an_orbs_are_unknown(self) -> None:
        config = {
            "version": 2.1,
            "orbs": {"node": "circleci/node@5.2"},
            "commands": {
                "lint": {
                    "parameters": {"strict": {"type": "boolean", "default": False}},
                    "steps": [{"run": "ruff check . --strict=<< parameters.strict >>"}, "deeper"],
                },
                "deeper": {"steps": [{"run": "mypy ."}]},
            },
            "jobs": {
                "check": {
                    "docker": [{"image": "cimg/python:3.13"}],
                    "steps": [
                        {"lint": {"strict": True}},
                        "node/install",
                        {"when": {"condition": True, "steps": [{"run": "pytest"}]}},
                    ],
                }
            },
        }
        facts = _facts(config)
        self.assertEqual(argvs(facts), [("ruff", "check", ".", "--strict=true"), ("mypy", "."), ("pytest",)])
        [unknown] = facts.of(Unknown)
        self.assertEqual(
            (unknown.subject, unknown.reason, unknown.hides),
            ("the step node/install", "it is a command of the orb node, which is not read", "commands"),
        )

    def test_a_command_that_runs_itself_is_followed_once(self) -> None:
        config = {
            "commands": {"loop": {"steps": [{"run": "pytest"}, "loop"]}},
            "jobs": {"j": {"docker": [{"image": "x"}], "steps": ["loop"]}},
        }
        facts = _facts(config)
        self.assertEqual(argvs(facts), [("pytest",)])
        self.assertEqual([unknown.reason for unknown in facts.of(Unknown)], ["it runs itself"])

    def test_a_background_step_cannot_fail_the_job(self) -> None:
        config = {
            "jobs": {
                "j": {
                    "docker": [{"image": "x"}],
                    "steps": [{"run": {"command": "./server", "background": True}}, {"run": "pytest"}],
                }
            }
        }
        advisories = {command.argv[0]: command.advisory for command in _facts(config).of(Command)}
        self.assertEqual(advisories, {"./server": "runs in the background", "pytest": ""})

    def test_an_orb_job_in_a_workflow_is_unknown(self) -> None:
        config = {"orbs": {"js": "circleci/node@7"}, "workflows": {"w": {"jobs": ["js/test"]}}}
        [unknown] = _facts(config).of(Unknown)
        self.assertEqual((unknown.subject, unknown.hides), ("the job js/test", "jobs"))
        self.assertEqual(unknown.reason, "it is a job of the orb js, which is not read")

    def test_each_job_a_workflow_names_that_is_not_defined_is_unknown(self) -> None:
        config = {
            "jobs": {"build": {"docker": [{"image": "x"}], "steps": [{"run": "echo hi"}]}},
            "workflows": {"w": {"jobs": ["lint", "docs", "build"]}},
        }
        facts = _facts(config)
        unknowns = [(found.subject, found.reason, found.origin.at) for found in facts.of(Unknown)]
        self.assertEqual(
            unknowns,
            [
                ("the job lint", "it is not defined", ("workflows", "w", "jobs", 0)),
                ("the job docs", "it is not defined", ("workflows", "w", "jobs", 1)),
            ],
        )
        self.assertEqual([command.argv for command in facts.of(Command)], [("echo", "hi")])

    def test_a_when_or_unless_step_runs_its_steps_as_its_condition_says(self) -> None:
        """Conditions are values or `equal`/`and`/`or`/`not`; one not known to be false has its steps read."""
        steps: list[object] = [
            {kind: {"condition": condition, "steps": [{"run": name}]}} for kind, condition, name in CONDITIONS
        ]
        steps.append({"when": {"steps": [{"run": "always"}]}})
        parameters = {"tool": {"default": "ruff"}, "strict": {"type": "boolean", "default": False}}
        config = {
            "commands": {"check": {"parameters": parameters, "steps": steps}},
            "jobs": {"j": {"docker": [{"image": "x"}], "steps": ["check"]}},
        }
        ran = [argv[0] for argv in argvs(_facts(config))]
        self.assertEqual(ran, ["ruff", "lax", "or", "branch", "re", "tag", "tagged", "list", "two", "always"])

    def test_a_steps_parameter_runs_the_steps_given(self) -> None:
        """A `steps` step runs the steps a parameter of type `steps` is given (none, by default)."""
        config = {
            "commands": {
                "around": {
                    "parameters": {"before": {"type": "steps", "default": []}},
                    "steps": [{"steps": "<< parameters.before >>"}, {"run": "pytest"}],
                }
            },
            "jobs": {
                "given": {"docker": [{"image": "x"}], "steps": [{"around": {"before": [{"run": "make"}]}}]},
                "default": {"docker": [{"image": "x"}], "steps": ["around"]},
            },
        }
        self.assertEqual(argvs(_facts(config)), [("make",), ("pytest",), ("pytest",)])

    def test_a_document_that_is_not_a_mapping_has_no_jobs(self) -> None:  # duplicate: ok
        self.assertEqual(_facts(["a"]).of(CiJob), ())


# The python orb's executor, with a tag, and its install-packages command.
POLYLITH = {
    "version": "2.1",
    "orbs": {"python": "circleci/python@4.0.0"},
    "jobs": {
        "test": {
            "executor": {"name": "python/default", "tag": "3.8"},
            "steps": [
                "checkout",
                {"python/install-packages": {"pkg-manager": "poetry"}},
                {"run": {"command": "poetry run flake8\npoetry run pytest\n", "name": "Linting and testing"}},
            ],
        }
    },
    "workflows": {"main": {"jobs": ["test"]}},
}

# An orb written in the config: its job runs its own executor and commands, named without its alias.
INLINE_ORB = {
    "orbs": {
        "tools": {
            "executors": {"py": {"docker": [{"image": "cimg/python:3.13"}]}},
            "commands": {
                "lint": {
                    "parameters": {"strict": {"type": "boolean", "default": False}},
                    "steps": [{"run": "ruff check --strict=<< parameters.strict >>"}],
                },
                "check": {"steps": [{"lint": {"strict": True}}, {"when": {"condition": True, "steps": ["lint"]}}]},
            },
            "jobs": {
                "test": {
                    "parameters": {"args": {"type": "string", "default": ""}},
                    "executor": "py",
                    "steps": ["check", {"run": "pytest << parameters.args >>"}],
                }
            },
        }
    },
    "workflows": {"w": {"jobs": [{"tools/test": {"args": "-x"}}]}},
}


class CircleCiOrbTests(unittest.TestCase):
    """Known orbs (`policy/circleci_orbs.toml`) and inline ones are read as the config's own (#478, #486, #489)."""

    def test_a_known_orbs_executor_gives_the_os_and_image_and_its_setup_command_runs_nothing(self) -> None:
        facts = _facts(POLYLITH)
        [job] = facts.of(CiJob)
        self.assertEqual((job.os, job.image), ("linux", "cimg/python:3.8"))
        self.assertEqual(facts.of(Unknown), ())
        ran = [command.argv for command in facts.of(Command) if not command.via]
        self.assertEqual(ran, [("poetry", "run", "flake8"), ("poetry", "run", "pytest")])

    def test_the_python_version_comes_from_the_orb_executor_s_image(self) -> None:
        files = {CONFIG: json.dumps(POLYLITH), "pyproject.toml": "[project]\nname = 'p'\n"}
        versions = [toolchain.version for job in ci_jobs(files) for toolchain in job.toolchains]
        self.assertEqual(versions, ["3.8"])

    def test_the_windows_orb_s_executors_run_windows(self) -> None:
        """`win/default`, a named server version, and codecov's upload command."""
        config = {
            "orbs": {"win": "circleci/windows@5.0.0", "codecov": "codecov/codecov@3.2.4"},
            "jobs": {
                "default": {"executor": {"name": "win/default", "shell": "cmd.exe"}, "steps": [{"run": "echo hi"}]},
                "older": {"executor": "win/server-2019", "steps": [{"run": "echo hi"}, "codecov/upload"]},
            },
        }
        facts = _facts(config)
        self.assertEqual({job.name: job.os for job in facts.of(CiJob)}, {"default": "windows", "older": "windows"})
        self.assertEqual(facts.of(Unknown), ())

    def test_the_node_orbs_install_packages_installs_from_the_lockfile_or_runs_the_command_given(self) -> None:
        """circleci/node's `install-packages` runs a locked install in `app-dir`, or `override-ci-command`."""
        steps = [
            "node/install-packages",
            {"node/install-packages": {"pkg-manager": "pnpm", "app-dir": "web"}},
            {"node/install-packages": {"pkg-manager": "yarn-berry"}},
            {"node/install-packages": {"override-ci-command": "npm install --no-audit"}},
        ]
        config = {
            "orbs": {"node": "circleci/node@7.3.0"},
            "jobs": {"j": {"docker": [{"image": "cimg/node:22.0"}], "steps": steps}},
        }
        facts = _facts(config)
        self.assertEqual(facts.of(Unknown), ())
        ran = [(command.argv, command.directory) for command in facts.of(Command) if not command.via]
        expected = [
            (("npm", "ci"), "."),
            (("pnpm", "install", "--frozen-lockfile"), "web"),
            (("yarn", "install", "--immutable"), "."),
            (("npm", "install", "--no-audit"), "."),
        ]
        self.assertEqual(ran, expected)

    def test_the_python_orbs_test_job_runs_pytest_or_unittest(self) -> None:
        """circleci/python's `test` job runs pytest or unittest through the package manager given, after installing."""
        entries = [
            "py/test",
            {"py/test": {"name": "poetry", "pkg-manager": "poetry", "test-tool-args": "-x"}},
            {"py/test": {"name": "unittest", "test-tool": "unittest", "pkg-manager": "pip"}},
            {
                "py/test": {
                    "name": "uv-unittest",
                    "test-tool": "unittest",
                    "pkg-manager": "uv",
                    "setup": [{"run": "pip install tox"}],
                }
            },
        ]
        config = {"orbs": {"py": "circleci/python@4.0.1"}, "workflows": {"w": {"jobs": entries}}}
        facts = _facts(config)
        self.assertEqual(facts.of(Unknown), ())
        self.assertEqual({(job.os, job.image) for job in facts.of(CiJob)}, {("linux", "cimg/python:3.14")})
        report = "--junit-xml=test-report/report.xml"
        expected = [
            ("pytest", report),
            ("poetry", "run", "pytest", report, "-x"),
            ("python", "-m", "unittest"),
            ("pip", "install", "tox"),
            ("uv", "run", "python", "-m", "unittest"),
        ]
        self.assertEqual([command.argv for command in facts.of(Command) if not command.via], expected)

    def test_the_python_orbs_install_packages_runs_the_steps_it_is_given(self) -> None:
        config = {
            "orbs": {"python": "circleci/python@4.0.0"},
            "jobs": {
                "j": {
                    "executor": "python/default",
                    "steps": [{"python/install-packages": {"pre-install-steps": [{"run": "make deps"}]}}],
                }
            },
        }
        self.assertEqual(argvs(_facts(config)), [("make", "deps")])

    def test_a_known_orbs_unlisted_part_is_unknown(self) -> None:
        config = {
            "orbs": {"python": "circleci/python@4.0.0"},
            "jobs": {"j": {"executor": "python/unlisted", "steps": ["python/dist"]}},
        }
        facts = _facts(config)
        self.assertEqual([job.os for job in facts.of(CiJob)], ["unknown"])
        [unknown] = facts.of(Unknown)
        reason = "it is a command of the orb python, which is not read"
        self.assertEqual((unknown.subject, unknown.reason), ("the step python/dist", reason))

    def test_an_inline_orb_is_read_as_its_source_defines_it(self) -> None:
        """An inline orb's job runs with the parameters given; its steps are placed at the workflow's entry."""
        facts = _facts(INLINE_ORB)
        [job] = facts.of(CiJob)
        self.assertEqual((job.name, job.os, job.image), ("tools/test", "linux", "cimg/python:3.13"))
        ran = [("ruff", "check", "--strict=true"), ("ruff", "check", "--strict=false"), ("pytest", "-x")]
        self.assertEqual(argvs(facts), ran)
        self.assertEqual(facts.of(Unknown), ())
        self.assertEqual({fact.origin.at for fact in facts.of(Command)}, {("workflows", "w", "jobs", 0)})

    def test_a_config_without_workflows_runs_its_own_jobs_not_an_orbs(self) -> None:
        config = {**INLINE_ORB, "workflows": None, "jobs": {"own": {"docker": [{"image": "x"}], "steps": []}}}
        self.assertEqual([job.name for job in _facts(config).of(CiJob)], ["own"])

    def test_an_inline_orbs_named_executor_and_malformed_parts_are_read_as_the_configs_would_be(self) -> None:
        """An executor named in a mapping is the orb's own; malformed parts run nothing."""
        orb = {
            "executors": {
                "py": {
                    "parameters": {"tag": {"default": "3.12"}},
                    "docker": [{"image": "cimg/python:<< parameters.tag >>"}],
                }
            },
            "commands": {"broken": "not a mapping"},
            "jobs": {
                "test": {
                    "executor": {"name": "py", "tag": "3.13"},
                    "steps": ["broken", {"a": 1, "b": 2}, {"run": "pytest"}],
                }
            },
        }
        config = {"orbs": {"tools": orb}, "workflows": {"w": {"jobs": ["tools/test"]}}}
        facts = _facts(config)
        self.assertEqual([job.image for job in facts.of(CiJob)], ["cimg/python:3.13"])
        self.assertEqual(argvs(facts), [("pytest",)])
        self.assertEqual(facts.of(Unknown), ())


ENTRIES = {
    "version": 2.1,
    "parameters": {"p": {"type": "string", "default": "pv"}},
    "executors": {"win": {"machine": {"image": "windows-server-2022-gui:current"}, "environment": {"X": "x"}}},
    "jobs": {
        "other": {"executor": "win", "environment": {"O": "o"}, "steps": [{"run": "echo a\\ b"}]},
        "build": {
            "parameters": {"v": {"type": "string", "default": "1"}, "w": {"type": "string"}, "x": "junk"},
            "docker": [{"image": "cimg/base:<< parameters.v >>"}],
            "environment": {"E": "e"},
            "steps": [
                {"run": "echo v<< parameters.v >> << pipeline.parameters.p >>"},
                {"when": {"condition": {"and": [True, {"equal": ["a", "a"]}]}, "steps": [{"run": "and-yes"}]}},
                {"when": {"condition": {"and": [True, False]}, "steps": [{"run": "and-no"}]}},
                {"when": {"condition": {"and": [True, "<< pipeline.git.branch >>"]}, "steps": [{"run": "and-maybe"}]}},
                {"when": {"condition": {"or": [False, 0]}, "steps": [{"run": "or-no"}]}},
                {"unless": {"condition": {"not": "true"}, "steps": [{"run": "not"}]}},
                {"when": {"condition": [1], "steps": [{"run": "list"}]}},
                {"unless": {"condition": "<< pipeline.git.branch >>", "steps": [{"run": "unless-unknown"}]}},
                {
                    "unless": {
                        "condition": {"and": [True, "<< pipeline.git.branch >>"]},
                        "steps": [{"run": "unless-and"}],
                    }
                },
                {"unless": {"condition": {"and": [True, {"equal": ["a", "a"]}]}, "steps": [{"run": "unless-true"}]}},
            ],
        },
    },
    "workflows": {
        "w": {
            "jobs": [
                "build",
                {
                    "build": {
                        "name": "m",
                        "pre-steps": [{"run": "pre"}],
                        "post-steps": [{"run": "post"}],
                        "matrix": {"parameters": {"v": ["2", "3"], "z": "only"}, "exclude": [{"v": "3", "z": "only"}]},
                    }
                },
                {"a": {}, "b": {}},
                {"missing": {}},
                {"other": "not a mapping"},
            ]
        },
        "bad": "x",
    },
}


class WorkflowEntryTests(unittest.TestCase):
    def test_each_entry_runs_its_job_with_its_executor_matrix_and_pipeline_parameters(self) -> None:
        """A parameter without a default stays unset; a matrix value may be one scalar; an entry naming two jobs is
        skipped, one whose configuration is no mapping runs as it is; a Windows executor's lines are PowerShell."""
        facts = _facts(ENTRIES)
        jobs = [(job.id, dict(job.matrix), job.image, dict(job.env), job.origin.at) for job in facts.of(CiJob)]
        here, build = f"{CONFIG}:w:", ("jobs", "build")
        self.assertEqual(
            jobs,
            [
                (f"{here}build", {}, "cimg/base:1", {"E": "e"}, build),
                (f"{here}m", {"v": "2", "z": "only"}, "cimg/base:2", {"E": "e"}, build),
                (f"{here}other", {}, None, {"X": "x", "O": "o"}, ("jobs", "other")),
            ],
        )
        self.assertEqual([job.os for job in facts.of(CiJob)], ["linux", "linux", "windows"])
        other = [(found.argv, found.origin.at) for found in facts.of(Command) if found.job == f"{here}other"]
        self.assertEqual(other, [(("echo", "a\\", "b"), ("jobs", "other", "steps", 0, "run"))])
        unknown = [(found.subject, found.origin.at) for found in facts.of(Unknown)]
        self.assertEqual(unknown, [("the job missing", ("workflows", "w", "jobs", 3))])

    def test_a_condition_runs_its_steps_unless_known_otherwise(self) -> None:
        """`and` is false if any operand is, unknown if any is unknown (a pipeline value); a list is unknown."""
        facts = _facts(ENTRIES)
        here = f"{CONFIG}:w:"
        ran = ["and-yes", "and-maybe", "not", "list", "unless-unknown", "unless-and"]
        commands = [(found.job, " ".join(found.argv)) for found in facts.of(Command) if not found.job.endswith("other")]
        expected = [(f"{here}build", line) for line in ("echo v1 pv", *ran)]
        expected += [(f"{here}m", line) for line in ("pre", "echo v2 pv", *ran, "post")]
        self.assertEqual(commands, expected)
        steps = [found.origin.at for found in facts.of(Command) if found.job == f"{here}m"]
        self.assertEqual(
            (steps[0], steps[-1]), (("jobs", "build", "steps", 0, "run"), ("jobs", "build", "steps", 11, "run"))
        )

    def test_workflows_that_are_no_mapping_are_as_none(self) -> None:
        config = {"version": 2.1, "jobs": {"b": {"docker": [{"image": "x"}], "steps": [{"run": "echo"}]}}}
        alone = _facts(config)
        self.assertEqual([job.name for job in alone.of(CiJob)], ["b"])
        self.assertEqual(_facts({**config, "workflows": "x"}).as_dicts(), alone.as_dicts())
