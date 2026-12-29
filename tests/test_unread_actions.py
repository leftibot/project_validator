"""Other repositories' actions: modelled, counted as fuzzing, or listed as setup, so they are not unknown; the
unknown for an unread action tells the project what to do (upstream #478)."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from emptyproof.checks.fuzz_testing import fuzz_testing
from emptyproof.core import Options
from emptyproof.ecosystems.python import PYTHON
from emptyproof.facts import ActionStep, Command, Origin, Unknown
from emptyproof.facts.expansion import expanded, known_actions, known_expanders
from tests.support import (
    GITHUB_WORKFLOW,
    WELL_CONFIGURED_PYTHON,
    argvs,
    github_action,
    github_steps,
    make_context,
    project_facts,
    run_as,
    temp_project,
    workflow_steps,
)

CIFUZZ = "google/oss-fuzz/infra/cifuzz/actions"
CLUSTERFUZZLITE = "google/clusterfuzzlite/actions"


def _runs(uses: str, **inputs: str) -> list[tuple[str, ...]]:
    """What the action `uses` runs with `inputs` (written with `_` for `-`), where nothing it runs is unknown."""
    facts = project_facts(github_action(uses, **{name.replace("_", "-"): value for name, value in inputs.items()}))
    if facts.of(Unknown):
        raise AssertionError(facts.of(Unknown))
    return [command.argv for command in facts.of(Command) if not command.via]


class UnreadActionHintTests(unittest.TestCase):
    def test_the_unknown_says_what_the_project_can_do_not_where_the_validator_keeps_its_tables(self) -> None:
        """The hint names a plain `run:` step, not the validator's own tables (upstream #478)."""
        [unknown] = project_facts(github_steps("uses: some-org/lint-action@v1")).of(Unknown)
        self.assertIn("run the tool it runs in a plain `run:` step", unknown.reason)
        self.assertNotIn("inert_actions", unknown.reason)
        self.assertNotIn("emptyproof", unknown.reason)

    def test_the_hint_is_short_and_says_what_is_not_read(self) -> None:
        """The hint repeats for every use, so it is one short sentence, leading with what is unread (upstream #549)."""
        [unknown] = project_facts(github_steps("uses: some-org/lint-action@v1")).of(Unknown)
        self.assertTrue(unknown.reason.startswith("its action.yml is not read"), unknown.reason)
        self.assertLess(len(unknown.reason), 100)
        self.assertNotIn("(", unknown.reason)


def _script(text: str) -> dict[str, object]:
    """A step that runs `text` with actions/github-script."""
    return {"uses": "actions/github-script@v7", "with": {"script": text}}


class JobsOfActionsTests(unittest.TestCase):
    """An unread action is said of a job that runs no command (upstream #273)."""

    def test_every_unread_action_of_a_job_that_runs_nothing_is_said(self) -> None:
        steps = ("uses: some-org/lint-action@v1", "uses: other-org/check-action@v2", "uses: actions/checkout@v4")
        subjects = [unknown.subject for unknown in project_facts(github_steps(*steps)).of(Unknown)]
        self.assertEqual(subjects, ["the action some-org/lint-action@v1", "the action other-org/check-action@v2"])

    def test_none_is_said_of_a_job_whose_action_runs_a_command(self) -> None:
        steps = workflow_steps({"uses": "some-org/lint-action@v1"}, _script("await exec.exec('make', ['check'])"))
        facts = project_facts({**steps, "Makefile": "check:\n\ttrue\n"})
        self.assertIn(("make", "check"), argvs(facts))
        self.assertEqual(facts.of(Unknown), ())

    def test_what_an_action_s_command_runs_is_read_for_the_os_its_job_runs_on(self) -> None:
        makefile = "check:\nifeq ($(OS),Windows_NT)\n\tbuild.bat\nelse\n\t./build.sh\nendif\n"
        steps = workflow_steps(_script("await exec.exec('make', ['check'])"))
        self.assertEqual(argvs(project_facts({**steps, "Makefile": makefile})), [("make", "check"), ("./build.sh",)])

    def test_what_an_action_s_command_runs_is_read_for_any_os_where_its_job_is_not_known(self) -> None:
        """A step with no job before it, as none is extracted: asked of the expansion itself."""
        step = ActionStep(origin=Origin(path=GITHUB_WORKFLOW), job="build", uses="actions/github-script@v7")
        step = replace(step, inputs={"script": "await exec.exec('make', ['check'])"})
        with temp_project({"Makefile": "check:\n\ttrue\n"}) as root:
            found = list(expanded([step], make_context(root), known_expanders(), known_actions()))
        self.assertEqual([fact.argv for fact in found if isinstance(fact, Command)], [("make", "check"), ("true",)])

    def test_what_an_action_s_command_leaves_unknown_is_of_its_job(self) -> None:
        [unknown] = project_facts(workflow_steps(_script("await exec.exec('sh', ['./run.sh'])"))).of(Unknown)
        self.assertEqual((unknown.subject, unknown.job), ("the script run.sh", f"{GITHUB_WORKFLOW}:build"))


class GithubScriptTests(unittest.TestCase):
    def test_a_script_s_literal_calls_are_commands(self) -> None:
        """pylint's `exec.exec('git', ['rev-parse', ...])` runs git; a computed call stays unknown."""
        script = "const sha = await exec.getExecOutput('git', ['rev-parse', 'HEAD'])"
        self.assertEqual(_runs("actions/github-script@v7", script=script), [("git", "rev-parse", "HEAD")])
        computed = project_facts(github_action("actions/github-script@v7", script="await exec.exec(tool, [])"))
        [unknown] = computed.of(Unknown)
        self.assertIn("actions/github-script", unknown.subject)

    def test_an_unchecked_call_counts_only_if_the_script_checks_it(self) -> None:
        facts = project_facts(github_action("actions/github-script@v7", script="spawnSync('make', ['check'])"))
        [command] = [command for command in facts.of(Command) if not command.via]
        self.assertEqual(command.requires, "the script fails the step when the program fails")

    def test_a_script_s_commands_keep_what_the_step_says(self) -> None:
        """Folder, `if:`, `continue-on-error` and `env:`; only an unchecked call requires anything."""
        script = "await exec.exec('git', ['status'])\nspawnSync('git', ['diff'])"
        step = {
            "if": "github.event_name == 'push'",
            "continue-on-error": True,
            "uses": "actions/github-script@v7",
            "with": {"script": script, "working-directory": "sub"},
            "env": {"CI_MODE": "full"},
        }
        found = [
            (command.argv[1], command.directory, command.condition, command.advisory, command.env, command.requires)
            for command in project_facts(workflow_steps(step)).of(Command)
        ]
        said = ("sub", "github.event_name == 'push'", "continue-on-error", {"CI_MODE": "full"})
        unchecked = "the script fails the step when the program fails"
        self.assertEqual(found, [("status", *said, ""), ("diff", *said, unchecked)])

    def test_a_computed_call_is_unknown_without_a_version_too(self) -> None:
        facts = project_facts(github_action("actions/github-script", script="await exec.exec(tool, [])"))
        self.assertEqual([unknown.subject for unknown in facts.of(Unknown)], ["the action actions/github-script"])


class SetupActionTests(unittest.TestCase):
    def test_setup_actions_run_nothing_of_the_project(self) -> None:
        """Setup actions install or cache a tool without running it."""
        for uses in (
            "actions-rs/toolchain@v1",
            "pnpm/action-setup@v4",
            "hendrikmuhs/ccache-action@v1.2",
            "seanmiddleditch/gha-setup-ninja@v5",
        ):
            with self.subTest(uses=uses):
                self.assertEqual(project_facts(github_steps(f"uses: {uses}")).of(Unknown), ())


class ActionsRsCargoTests(unittest.TestCase):
    def test_cargo_runs_its_command_with_its_arguments(self) -> None:
        """`actions-rs/cargo` runs `cargo <command> <args>`."""
        self.assertEqual(
            _runs("actions-rs/cargo@v1", command="test", args="--all-features --workspace"),
            [("cargo", "test", "--all-features", "--workspace")],
        )

    def test_cargo_runs_the_toolchain_it_names_or_through_cross(self) -> None:
        self.assertEqual(
            _runs("actions-rs/cargo@v1", command="build", toolchain="nightly"), [("cargo", "+nightly", "build")]
        )
        self.assertEqual(_runs("actions-rs/cargo@v1", command="test", use_cross="true"), [("cross", "test")])

    def test_cargo_without_a_command_runs_nothing(self) -> None:
        self.assertEqual(_runs("actions-rs/cargo@v1"), [])


class RunCMakeTests(unittest.TestCase):
    def test_run_cmake_configures_builds_and_tests_its_presets(self) -> None:
        """`lukka/run-cmake` runs its presets, with additional arguments written as a list."""
        self.assertEqual(
            _runs(
                "lukka/run-cmake@v10",
                configurePreset="host",
                buildPreset="host-Debug",
                testPreset="host",
                configurePresetAdditionalArgs="['-DCMAKE_C_COMPILER_LAUNCHER=ccache', \"-DX=a b\"]",
                testPresetAdditionalArgs="['--output-on-failure']",
            ),
            [
                ("cmake", "--preset", "host", "-DCMAKE_C_COMPILER_LAUNCHER=ccache", "-DX=a b"),
                ("cmake", "--build", "--preset", "host-Debug"),
                ("ctest", "--preset", "host", "--output-on-failure"),
            ],
        )

    def test_run_cmake_runs_a_workflow_preset_and_packages(self) -> None:
        self.assertEqual(_runs("lukka/run-cmake@v10", workflowPreset="ci"), [("cmake", "--workflow", "--preset", "ci")])
        self.assertEqual(
            _runs("lukka/run-cmake@v10", configurePreset="rel", packagePreset="zip"),
            [("cmake", "--preset", "rel"), ("cpack", "--preset", "zip")],
        )

    def test_run_cmake_v3_configures_and_builds_its_cmakelists(self) -> None:
        """`lukka/run-cmake@v3` configures from its CMakeLists.txt inputs and builds."""
        self.assertEqual(
            _runs(
                "lukka/run-cmake@v3",
                cmakeListsOrSettingsJson="CMakeListsTxtAdvanced",
                cmakeListsTxtPath="src/CMakeLists.txt",
                buildDirectory="out",
                cmakeBuildType="Release",
                cmakeAppendedArgs="-DWERROR=ON",
                buildWithCMake="true",
            ),
            [
                ("cmake", "-S", "src", "-B", "out", "-DCMAKE_BUILD_TYPE=Release", "-DWERROR=ON"),
                ("cmake", "--build", "out"),
            ],
        )
        self.assertEqual(
            _runs("lukka/run-cmake@v3", cmakeListsOrSettingsJson="CMakeListsTxtBasic"),
            [("cmake", "-S", ".")],
        )

    def test_additional_arguments_that_are_no_list_of_quoted_strings_are_unknown(self) -> None:
        for written in ("-DX", "['-DX' -DY]"):
            with self.subTest(written=written):
                inputs = {"configurePreset": "x", "configurePresetAdditionalArgs": written}
                facts = project_facts(github_action("lukka/run-cmake@v10", **inputs))
                [unknown] = facts.of(Unknown)
                self.assertEqual((unknown.subject, unknown.hides), ("the action lukka/run-cmake@v10", "commands"))
                self.assertEqual(argvs(facts), [])


class FuzzingActionTests(unittest.TestCase):
    def test_cifuzz_and_clusterfuzzlite_are_known_and_run_the_fuzzers(self) -> None:
        """A CIFuzz or ClusterFuzzLite job counts for fuzz-testing and hides no other gate's tool."""
        for actions in (CIFUZZ, CLUSTERFUZZLITE):
            # Fuzzing Python: `language` defaults to c++ (#890).
            steps = [
                {"uses": f"{actions}/{name}@v1", "with": {"language": "python"}}
                for name in ("build_fuzzers", "run_fuzzers")
            ]
            workflow = {"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": steps}}}
            with self.subTest(actions=actions):
                files = {**WELL_CONFIGURED_PYTHON, GITHUB_WORKFLOW: json.dumps(workflow)}
                self.assertEqual(project_facts(files).of(Unknown), ())
                # Allowing unknowns: whether OSS-Fuzz keeps CIFuzz's corpus is outside the repository (#557).
                result = run_as(self, fuzz_testing, files, PYTHON, options=Options(allow_unknown=True))
                self.assertTrue(result.message.startswith("fuzz targets in 1 file, run by"), result)


if __name__ == "__main__":
    unittest.main()
