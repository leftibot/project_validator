"""A mutation tool's run mutates the project's code, incrementally when it can."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from emptyproof.c_family.mutation import DEXTOOL, MULL, MUTANT_STRAIN
from emptyproof.checks.mutation_testing import mutation_testing
from emptyproof.core import Result, Status
from emptyproof.ecosystems.dotnet.mutation import STRYKER_NET
from emptyproof.ecosystems.go import GO_MUTESTING, GREMLINS
from emptyproof.ecosystems.javascript.mutation import STRYKER_JS
from emptyproof.ecosystems.jvm.mutation import PIT
from emptyproof.ecosystems.model import C_AND_CXX
from emptyproof.ecosystems.php.mutation import INFECTION
from emptyproof.ecosystems.python.mutation import COSMIC_RAY, MUTATEST, MUTMUT
from emptyproof.ecosystems.ruby.mutation import MUTANT
from emptyproof.ecosystems.rust.mutation import CARGO_MUTANTS
from emptyproof.ecosystems.swift import MUTER
from emptyproof.facts import Facts, Origin
from emptyproof.facts.build import Applies, CompilerOption
from emptyproof.facts.mutation import (
    INCREMENTAL,
    MUTATION,
    REPORTS,
    RUNS,
    gate_table,
    incremental_when,
    mutated,
    mutation_tool,
)
from emptyproof.facts.tools import InertRun, Run, Tool, ToolRun
from tests.support import GITHUB_WORKFLOW, command, github_job, make_context, project_facts, temp_project


class MutationAspectTests(unittest.TestCase):
    def test_a_tool_can_run_and_optionally_run_incrementally(self) -> None:
        tool = mutation_tool(name="x", languages=frozenset({"Python"}), how="x run", runs=lambda c, f: None)
        self.assertEqual(tool.can, {MUTATION: {RUNS: "x run"}})
        tool = mutation_tool(
            name="x",
            languages=frozenset({"Python"}),
            how="x run",
            runs=lambda c, f: None,
            incremental_how="x run --since",
        )
        self.assertEqual(tool.can[MUTATION], {RUNS: "x run", INCREMENTAL: "x run --since"})

    def test_a_tool_without_a_definition_defines_nothing(self) -> None:
        tool = mutation_tool(name="x", languages=frozenset({"Python"}), how="x", runs=lambda c, f: None)
        self.assertEqual(tool.defined(MUTATION, Facts()), ())

    def test_a_run_provides_runs_and_optionally_incremental(self) -> None:
        self.assertEqual(mutated().provides, {MUTATION: frozenset({RUNS})})
        self.assertEqual(mutated(incremental=True).provides, {MUTATION: frozenset({RUNS, INCREMENTAL})})
        self.assertTrue(mutated(heuristic=True).heuristic)


class IncrementalWhenTests(unittest.TestCase):
    def test_a_claim_of_a_prefix_incremental_when_an_option_is_given(self) -> None:
        claim = incremental_when("tool", "go", options=("--since", "--diff"))
        for line, incremental in (
            ("tool go", False),
            ("tool go --since main", True),
            ("tool go --diff=main", True),
            ("tool go --since:main", True),
            ("tool go --sincere", False),
        ):
            expected = {MUTATION: frozenset({RUNS, INCREMENTAL} if incremental else {RUNS})}
            self.assertEqual(provided(claim(command(line), Facts())), expected, line)
        self.assertIsNone(claim(command("tool stop"), Facts()))


def ci_tool_runs(files: dict[str, str]) -> tuple[ToolRun, ...]:
    with temp_project(files) as root:
        return make_context(root).facts.of(ToolRun)


def make_context_runs(files: dict[str, str]) -> tuple[InertRun, ...]:
    with temp_project(files) as root:
        return make_context(root).facts.of(InertRun)


def provided(run: Run | None) -> Mapping[str, frozenset[str]]:
    if run is None:
        raise AssertionError("no run claimed")
    return run.provides


class PythonMutationTests(unittest.TestCase):
    def test_mutmut_run_is_a_run(self) -> None:
        run = MUTMUT.claims(command("mutmut run"), Facts())
        self.assertEqual(provided(run), {MUTATION: frozenset({RUNS})})

    def test_mutmut_run_with_mutant_names_is_incremental_and_heuristic(self) -> None:
        run = MUTMUT.claims(command("mutmut run 'emptyproof.text.*'"), Facts())
        self.assertEqual(provided(run)[MUTATION], frozenset({RUNS, INCREMENTAL}))
        self.assertTrue(run and run.heuristic)
        for line in (
            "mutmut run --max-children 4",
            "mutmut run --max-children=4",
            "mutmut run --paths-to-mutate src",
            "mutmut run --runner pytest",
            "mutmut run --tests-dir t",
        ):
            plain = MUTMUT.claims(command(line), Facts())
            self.assertEqual(provided(plain)[MUTATION], frozenset({RUNS}), line)
        named = MUTMUT.claims(command("mutmut run --max-children=4 'app.*'"), Facts())
        self.assertEqual(provided(named)[MUTATION], frozenset({RUNS, INCREMENTAL}))

    def test_mutmut_other_subcommands_are_not_runs(self) -> None:
        for line in ("mutmut results", "mutmut show 3", "mutmut browse"):
            self.assertIsNone(MUTMUT.claims(command(line), Facts()), line)

    def test_mutmut_through_a_launcher(self) -> None:
        self.assertIsNotNone(MUTMUT.claims(command("mutmut run", env={}), Facts()))
        files = {**github_job("ubuntu-latest", "uv run mutmut run"), "pyproject.toml": "[project]\nname='a'\n"}
        self.assertIn("mutmut", {run.tool for run in ci_tool_runs(files)})

    def test_cosmic_ray_and_mutatest(self) -> None:
        self.assertIsNotNone(COSMIC_RAY.claims(command("cosmic-ray exec config.toml session.sqlite"), Facts()))
        self.assertIsNone(COSMIC_RAY.claims(command("cosmic-ray init config.toml session.sqlite"), Facts()))
        self.assertIsNotNone(MUTATEST.claims(command("mutatest -s src -n 50"), Facts()))

    def test_mutmut_is_defined_by_its_pyproject_table_or_setup_cfg_section(self) -> None:
        facts = project_facts({"pyproject.toml": "[tool.mutmut]\nsource_paths = ['src']\n"})
        self.assertEqual(MUTMUT.defined(MUTATION, facts), ("pyproject.toml",))
        facts = project_facts({"setup.cfg": "[mutmut]\npaths_to_mutate=src\n"})
        self.assertEqual(MUTMUT.defined(MUTATION, facts), ("setup.cfg",))


class CMutationTests(unittest.TestCase):
    def test_mull_runner_and_mull_cxx_are_runs(self) -> None:
        for line in ("mull-runner build/tests", "mull-cxx -test-framework=GoogleTest a.out"):
            self.assertEqual(provided(MULL.claims(command(line), Facts())), {MUTATION: frozenset({RUNS})}, line)
        self.assertIsNone(MULL.claims(command("cmake --build build"), Facts()))

    def test_a_build_with_the_mull_plugin_is_not_a_run(self) -> None:
        option = CompilerOption(
            origin=Origin(path="CMakeLists.txt"),
            build_system="CMake",
            option="-fpass-plugin=/usr/lib/mull-ir-frontend-18",
            applies=Applies(),
        )
        for line in ("cmake --build build", "make", "ninja -C build"):
            self.assertIsNone(MULL.claims(command(line), Facts([option])), line)

    def test_dextool_mutate_is_a_run(self) -> None:
        self.assertIsNotNone(DEXTOOL.claims(command("dextool mutate test"), Facts()))
        self.assertIsNone(DEXTOOL.claims(command("dextool admin"), Facts()))

    def test_mutant_strain_run_is_a_run_of_c_and_cxx(self) -> None:
        """Upstream #981: `mutant_strain run`; no other subcommand mutates."""
        run = MUTANT_STRAIN.claims(command("mutant_strain run --build-dir build"), Facts())
        self.assertEqual(provided(run), {MUTATION: frozenset({RUNS})})
        for line in ("mutant_strain --version", "mutant_strain report", "strain run"):
            self.assertIsNone(MUTANT_STRAIN.claims(command(line), Facts()), line)
        self.assertEqual(MUTANT_STRAIN.languages, C_AND_CXX)

    def test_mutant_strain_since_is_incremental(self) -> None:
        for line in ("mutant_strain run --build-dir b --since main", "mutant_strain run --since=origin/main"):
            self.assertEqual(provided(MUTANT_STRAIN.claims(command(line), Facts())), RUN_INCREMENTALLY, line)
        self.assertEqual(MUTANT_STRAIN.can[MUTATION][INCREMENTAL], "mutant_strain run --since <ref>")

    def test_mutant_strain_is_defined_by_mutant_strain_toml(self) -> None:
        facts = project_facts({"mutant_strain.toml": "exclude = ['third_party/*']\n"})
        self.assertEqual(MUTANT_STRAIN.defined(MUTATION, facts), ("mutant_strain.toml",))

    def test_mull_is_defined_by_mull_yml(self) -> None:
        facts = project_facts({"mull.yml": "mutators: [cxx_add_to_sub]\n", ".dextool_mutate.toml": "[x]\n"})
        self.assertEqual(MULL.defined(MUTATION, facts), ("mull.yml",))
        self.assertEqual(DEXTOOL.defined(MUTATION, facts), (".dextool_mutate.toml",))


class RustMutationTests(unittest.TestCase):
    def test_cargo_mutants_is_a_run(self) -> None:
        run = CARGO_MUTANTS.claims(command("cargo mutants"), Facts())
        self.assertEqual(provided(run), {MUTATION: frozenset({RUNS})})
        self.assertIsNone(CARGO_MUTANTS.claims(command("cargo test"), Facts()))

    def test_in_diff_is_incremental(self) -> None:
        for line in ("cargo mutants --in-diff changes.diff", "cargo mutants --in-diff=changes.diff"):
            run = CARGO_MUTANTS.claims(command(line), Facts())
            self.assertEqual(provided(run)[MUTATION], frozenset({RUNS, INCREMENTAL}), line)
            self.assertFalse(run and run.heuristic, line)

    def test_cargo_mutants_is_defined_by_cargo_mutants_toml(self) -> None:
        facts = project_facts({"Cargo.toml": "[package]\nname='a'\n", ".cargo/mutants.toml": "timeout = 60\n"})
        self.assertEqual(CARGO_MUTANTS.defined(MUTATION, facts), (".cargo/mutants.toml",))
        self.assertEqual(CARGO_MUTANTS.defined(MUTATION, project_facts({"mutants.toml": ""})), ())


class GoMutationTests(unittest.TestCase):
    def test_gremlins_unleash_is_a_run(self) -> None:
        self.assertEqual(provided(GREMLINS.claims(command("gremlins unleash"), Facts())), {MUTATION: frozenset({RUNS})})
        self.assertIsNone(GREMLINS.claims(command("gremlins run"), Facts()))
        line = "go run github.com/go-gremlins/gremlins/cmd/gremlins@latest unleash"
        self.assertIn(
            "gremlins", {run.tool for run in ci_tool_runs({**github_job("ubuntu-latest", line), "main.go": ""})}
        )

    def test_gremlins_diff_is_incremental(self) -> None:
        run = GREMLINS.claims(command("gremlins unleash --diff origin/main"), Facts())
        self.assertEqual(provided(run)[MUTATION], frozenset({RUNS, INCREMENTAL}))

    def test_go_mutesting_is_a_run(self) -> None:
        self.assertIsNotNone(GO_MUTESTING.claims(command("go-mutesting ./..."), Facts()))
        self.assertIsNone(GO_MUTESTING.claims(command("go test ./..."), Facts()))


def _pom(plugin: str = "") -> dict[str, str]:
    return {"pom.xml": f"<project><build><plugins>{plugin}</plugins></build></project>\n"}


PIT_PLUGIN = (
    "<plugin><groupId>org.pitest</groupId><artifactId>pitest-maven</artifactId>"
    "<executions><execution><goals><goal>mutationCoverage</goal></goals></execution></executions></plugin>"
)
RUN_ONLY = {MUTATION: frozenset({RUNS})}
RUN_INCREMENTALLY = {MUTATION: frozenset({RUNS, INCREMENTAL})}


class JavaScriptMutationTests(unittest.TestCase):
    def test_stryker_run_is_a_run(self) -> None:
        self.assertEqual(provided(STRYKER_JS.claims(command("stryker run"), Facts())), RUN_ONLY)
        runs = ci_tool_runs({**github_job("ubuntu-latest", "npx stryker run"), "index.js": ""})
        self.assertIn("StrykerJS", {run.tool for run in runs})
        self.assertIsNone(STRYKER_JS.claims(command("stryker init"), Facts()))

    def test_incremental_is_incremental_and_since_is_not_a_stryker_js_option(self) -> None:
        self.assertEqual(provided(STRYKER_JS.claims(command("stryker run --incremental"), Facts())), RUN_INCREMENTALLY)
        self.assertEqual(provided(STRYKER_JS.claims(command("stryker run --since main"), Facts())), RUN_ONLY)

    def test_defined_by_its_config_file(self) -> None:
        for name in ("stryker.config.json", "stryker.config.mjs", "stryker.config.js", "stryker.config.cjs"):
            self.assertEqual(STRYKER_JS.defined(MUTATION, project_facts({name: "{}"})), (name,), name)
        facts = project_facts({"stryker.conf.json": "{}"})
        self.assertEqual(STRYKER_JS.defined(MUTATION, facts), ("stryker.conf.json",))


class JvmMutationTests(unittest.TestCase):
    def _claim(self, line: str, files: dict[str, str]) -> Run | None:
        return PIT.claims(command(line), project_facts(files))

    def test_the_goal_on_the_command_line_is_a_run(self) -> None:
        for line in ("mvn org.pitest:pitest-maven:mutationCoverage", "mvn pitest:mutationCoverage"):
            self.assertEqual(provided(self._claim(line, _pom())), RUN_ONLY, line)

    def test_pit_bound_to_verify_runs(self) -> None:
        run = self._claim("mvn verify", _pom(PIT_PLUGIN))
        self.assertEqual(provided(run), RUN_ONLY)
        self.assertEqual(PIT.defined(MUTATION, project_facts(_pom(PIT_PLUGIN))), ("pom.xml",))

    def test_verify_without_the_plugin_is_not_a_run(self) -> None:
        self.assertIsNone(self._claim("mvn verify", _pom()))

    def test_scm_mutation_coverage_is_incremental(self) -> None:
        for line in ("mvn pitest:scmMutationCoverage", "mvn pitest:mutationCoverage -DwithHistory"):
            self.assertEqual(provided(self._claim(line, _pom())), RUN_INCREMENTALLY, line)
        self.assertEqual(provided(self._claim("./gradlew pitest --features=+history", {})), RUN_ONLY)

    def test_gradle_pitest_task_is_a_run(self) -> None:
        plugin = 'plugins {\n    id("info.solidsoft.pitest") version "1.15.0"\n}\n'
        files = {"build.gradle.kts": plugin + 'tasks.check { dependsOn("pitest") }\n'}
        self.assertEqual(provided(self._claim("./gradlew pitest", {})), RUN_ONLY)
        self.assertEqual(provided(self._claim("./gradlew check", files)), RUN_ONLY)
        self.assertIsNone(self._claim("./gradlew check", {"build.gradle.kts": plugin}))
        self.assertIsNone(self._claim("./gradlew check", {}))


class DotnetMutationTests(unittest.TestCase):
    def test_dotnet_stryker_is_a_run(self) -> None:
        self.assertEqual(provided(STRYKER_NET.claims(command("dotnet stryker"), Facts())), RUN_ONLY)
        self.assertIsNone(STRYKER_NET.claims(command("dotnet test"), Facts()))

    def test_since_is_incremental(self) -> None:
        for line in ("dotnet stryker --since", "dotnet stryker --since:main"):
            self.assertEqual(provided(STRYKER_NET.claims(command(line), Facts())), RUN_INCREMENTALLY, line)

    def test_defined_by_stryker_config_json(self) -> None:
        facts = project_facts({"stryker-config.json": "{}"})
        self.assertEqual(STRYKER_NET.defined(MUTATION, facts), ("stryker-config.json",))


class PhpMutationTests(unittest.TestCase):
    def test_infection_is_a_run(self) -> None:
        for line in ("vendor/bin/infection", "infection --threads=4"):
            self.assertEqual(provided(INFECTION.claims(command(line), Facts())), RUN_ONLY, line)
        self.assertIsNone(INFECTION.claims(command("composer test"), Facts()))

    def test_git_diff_options_are_incremental(self) -> None:
        for line in ("infection --git-diff-filter=AM", "vendor/bin/infection --git-diff-lines"):
            self.assertEqual(provided(INFECTION.claims(command(line), Facts())), RUN_INCREMENTALLY, line)

    def test_defined_by_infection_json5(self) -> None:
        for name in ("infection.json5", "infection.json", "infection.json5.dist", "infection.json.dist"):
            self.assertEqual(INFECTION.defined(MUTATION, project_facts({name: "{}"})), (name,), name)


class RubyMutationTests(unittest.TestCase):
    def test_mutant_run_is_a_run(self) -> None:
        for line in ("mutant run", "mutant run -- 'App*'"):
            self.assertEqual(provided(MUTANT.claims(command(line), Facts())), RUN_ONLY, line)
        runs = ci_tool_runs({**github_job("ubuntu-latest", "bundle exec mutant run"), "lib/app.rb": ""})
        self.assertIn("mutant", {run.tool for run in runs})
        self.assertIsNone(MUTANT.claims(command("mutant environment show"), Facts()))

    def test_since_is_incremental(self) -> None:
        self.assertEqual(provided(MUTANT.claims(command("mutant run --since origin/main"), Facts())), RUN_INCREMENTALLY)

    def test_defined_by_mutant_yml(self) -> None:
        for name in (".mutant.yml", "mutant.yml", "config/mutant.yml"):
            self.assertEqual(MUTANT.defined(MUTATION, project_facts({name: "integration: rspec\n"})), (name,), name)


class SwiftMutationTests(unittest.TestCase):
    def test_muter_is_a_run(self) -> None:
        self.assertEqual(provided(MUTER.claims(command("muter"), Facts())), RUN_ONLY)
        self.assertEqual(provided(MUTER.claims(command("muter run --skip-coverage"), Facts())), RUN_ONLY)
        self.assertIsNone(MUTER.claims(command("swift test"), Facts()))

    def test_defined_by_muter_conf_yml(self) -> None:
        facts = project_facts({"muter.conf.yml": "executable: /usr/bin/swift\n"})
        self.assertEqual(MUTER.defined(MUTATION, facts), ("muter.conf.yml",))


def _advisory(tool: Tool, line: str, files: dict[str, str] | None = None) -> str:
    """Why `tool`'s run of `line` can't fail CI on surviving mutants, in a project of `files`; "" when it can."""
    run = tool.claims(command(line), project_facts(files) if files else Facts())
    if run is None:
        raise AssertionError(f"no run claimed: {line}")
    return run.advisory


def _job_advisory(tool: str, files: dict[str, str], *steps: str) -> str:
    """The advisory reason of `tool`'s run in a project of `files` whose one GitHub job runs `steps`."""
    [found] = [
        run.advisory for run in ci_tool_runs({**files, **github_job("ubuntu-latest", *steps)}) if run.tool == tool
    ]
    return found


class SurvivorGateTests(unittest.TestCase):
    """A run counts only when something fails CI on the mutants that survive it (docs/rules.md section 1, #556)."""

    def assertGated(self, tool: Tool, line: str, files: dict[str, str] | None = None) -> None:
        self.assertEqual(_advisory(tool, line, files), "", line)

    def assertReportOnly(self, tool: Tool, line: str, files: dict[str, str] | None = None, why: str = "") -> None:
        found = _advisory(tool, line, files)
        self.assertTrue(found.startswith(REPORTS), (line, found))
        self.assertIn(why, found)

    def test_stryker_js_fails_only_under_a_break_threshold(self) -> None:
        def config(text: str, name: str = "stryker.config.json") -> dict[str, str]:
            return {name: text}

        self.assertGated(STRYKER_JS, "stryker run", config('{"thresholds": {"high": 80, "low": 60, "break": 60}}'))
        js = "export default { thresholds: { high: 80, low: 60, break: 50 } };"
        self.assertGated(STRYKER_JS, "stryker run", config(js, "stryker.config.mjs"))
        self.assertGated(STRYKER_JS, "stryker run", config('{"thresholds": {"break": 60}}', ".stryker.conf.json"))
        self.assertReportOnly(STRYKER_JS, "stryker run", config("{}"), "no thresholds.break set")
        for value in ("0", "null"):
            found = config(f'{{"thresholds": {{"break": {value}}}}}')
            self.assertReportOnly(STRYKER_JS, "stryker run", found, f"thresholds.break of {value}")
        self.assertReportOnly(
            STRYKER_JS, "stryker run", config("export default { thresholds: { break: null } };", "stryker.conf.js")
        )

    def test_stryker_js_reads_the_configuration_its_command_names(self) -> None:
        files = {"ci/stryker.json": '{"thresholds": {"break": 60}}'}
        self.assertEqual(_job_advisory("StrykerJS", {**files, "index.js": ""}, "npx stryker run ci/stryker.json"), "")

    def test_stryker_net_fails_under_break_at_or_its_configuration_s_break(self) -> None:
        for line in ("dotnet stryker --break-at 60", "dotnet stryker -b 60", "dotnet stryker --break-at:60"):
            self.assertGated(STRYKER_NET, line)
        config = {"stryker-config.json": '{"stryker-config": {"thresholds": {"high": 80, "low": 60, "break": 60}}}'}
        self.assertGated(STRYKER_NET, "dotnet stryker", config)
        self.assertReportOnly(STRYKER_NET, "dotnet stryker", None, "no thresholds.break or --break-at or -b set")
        self.assertReportOnly(STRYKER_NET, "dotnet stryker --break-at 0", None, "--break-at of 0 fails on none")
        both = "--break-at of 0 fails on none; -b of 0 fails on none"
        self.assertReportOnly(STRYKER_NET, "dotnet stryker --break-at 0 -b 0", None, both)

    def test_a_threshold_whose_value_is_not_known_is_unknown(self) -> None:
        run = STRYKER_NET.claims(command("dotnet stryker --break-at $BREAK"), Facts())
        self.assertEqual(
            run and run.unsettled, "whether it fails on surviving mutants: --break-at is $BREAK, not a number"
        )
        self.assertEqual(run and run.provides, {MUTATION: frozenset()})
        # A boolean is no number either.
        config = project_facts({"stryker.config.json": '{"thresholds": {"break": false}}'})
        run = STRYKER_JS.claims(command("stryker run"), config)
        self.assertEqual(
            run and run.unsettled,
            "whether it fails on surviving mutants: thresholds.break is False in stryker.config.json, not a number",
        )

    def test_pit_fails_under_a_mutation_or_test_strength_threshold_or_a_survivor_limit(self) -> None:
        def pom(configuration: str) -> dict[str, str]:
            return _pom(
                PIT_PLUGIN.replace("<executions>", f"<configuration>{configuration}</configuration><executions>")
            )

        for setting in (
            "<mutationThreshold>80</mutationThreshold>",
            "<testStrengthThreshold>70</testStrengthThreshold>",
            "<maxSurviving>0</maxSurviving>",
        ):
            self.assertGated(PIT, "mvn verify", pom(setting))
        self.assertGated(PIT, "mvn pitest:mutationCoverage -DmutationThreshold=80", _pom())
        self.assertReportOnly(
            PIT, "mvn verify", pom("<coverageThreshold>80</coverageThreshold>"), "no mutationThreshold"
        )
        self.assertReportOnly(
            PIT, "mvn verify", pom("<mutationThreshold>0</mutationThreshold>"), "mutationThreshold of 0"
        )
        self.assertReportOnly(PIT, "mvn verify", pom("<maxSurviving>-1</maxSurviving>"), "maxSurviving of -1")

    def test_pit_reads_the_gradle_pitest_block(self) -> None:
        plugin = 'plugins {\n    id("info.solidsoft.pitest") version "1.15.0"\n}\n'
        for block in ("pitest {\n    mutationThreshold = 80\n}\n", "pitest {\n    mutationThreshold.set(80)\n}\n"):
            self.assertGated(PIT, "./gradlew pitest", {"build.gradle.kts": plugin + block})
        self.assertReportOnly(PIT, "./gradlew pitest", {"build.gradle.kts": plugin}, "no mutationThreshold")

    def test_infection_fails_under_a_minimum_msi(self) -> None:
        for line in ("infection --min-msi=80", "vendor/bin/infection --min-covered-msi 90"):
            self.assertGated(INFECTION, line)
        self.assertGated(INFECTION, "infection", {"infection.json5": "{\n  // gate\n  minMsi: 80,\n}\n"})
        self.assertGated(INFECTION, "infection", {"infection.json": '{"minCoveredMsi": 90}'})
        self.assertReportOnly(INFECTION, "infection", {"infection.json5": "{}"}, "no minMsi")

    def test_gremlins_fails_under_an_efficacy_threshold_not_a_coverage_one(self) -> None:
        self.assertGated(GREMLINS, "gremlins unleash --threshold-efficacy 80")
        self.assertGated(GREMLINS, "gremlins unleash", {".gremlins.yaml": "unleash:\n  threshold:\n    efficacy: 80\n"})
        self.assertReportOnly(GREMLINS, "gremlins unleash --threshold-mcover 80")
        self.assertReportOnly(GREMLINS, "gremlins unleash --threshold-efficacy=0", None, "of 0")

    def test_mutatest_fails_at_its_exception_count(self) -> None:
        for line in ("mutatest -x 1", "mutatest --exception 3"):
            self.assertGated(MUTATEST, line)
        self.assertGated(MUTATEST, "mutatest", {"mutatest.ini": "[mutatest]\nexception = 1\n"})
        self.assertGated(MUTATEST, "mutatest", {"setup.cfg": "[tool:mutatest]\nexception = 1\n"})
        self.assertReportOnly(MUTATEST, "mutatest -n 10")

    def test_cargo_mutants_and_mutant_fail_on_survivors_by_default(self) -> None:
        self.assertGated(CARGO_MUTANTS, "cargo mutants --in-diff changes.diff")
        self.assertGated(MUTANT, "mutant run")

    def test_cargo_mutants_check_only_builds_the_mutants(self) -> None:
        files = {"Cargo.toml": "[package]\nname='a'\n", "src/lib.rs": ""}
        runs = make_context_runs({**files, **github_job("ubuntu-latest", "cargo mutants --check")})
        self.assertEqual(
            [(run.tool, run.reason) for run in runs],
            [("cargo-mutants", "it only builds the mutants: no test runs against them")],
        )

    def test_mull_runner_fails_on_survivors_unless_allowed(self) -> None:
        self.assertGated(MULL, "mull-runner build/tests")
        self.assertGated(MULL, "mull-runner --mutation-score-threshold 80 build/tests")
        self.assertReportOnly(
            MULL, "mull-runner --allow-surviving build/tests", None, "--allow-surviving lets them pass"
        )
        self.assertReportOnly(MULL, "mull-runner --mutation-score-threshold 0 build/tests", None, "of 0")
        self.assertReportOnly(MULL, "mull-cxx -test-framework=GoogleTest a.out", None, "mull-cxx never fails on them")

    def test_mutant_strain_fails_only_below_a_threshold(self) -> None:
        """Upstream #981: `--threshold PERCENT` is its only gate on survivors."""
        self.assertGated(MUTANT_STRAIN, "mutant_strain run --build-dir b --threshold 80")
        self.assertGated(MUTANT_STRAIN, "mutant_strain run --build-dir b --threshold=80 --since main")
        self.assertReportOnly(MUTANT_STRAIN, "mutant_strain run --build-dir b", None, "no --threshold set")
        self.assertReportOnly(MUTANT_STRAIN, "mutant_strain run --build-dir b --threshold 0", None, "of 0")

    def test_tools_with_no_survivor_gate_only_report(self) -> None:
        self.assertReportOnly(DEXTOOL, "dextool mutate test", None, "it has no option to fail on them")
        self.assertReportOnly(GO_MUTESTING, "go-mutesting ./...", None, "it exits 0 whatever survives")
        self.assertReportOnly(MUTER, "muter", None, "it exits 0 whatever survives, and nothing in its job checks")

    def test_mutmut_counts_with_a_check_of_its_results_in_its_job(self) -> None:
        """mutmut 3's `mutmut run` and `mutmut results` exit 0 whatever survives: the job must check the results."""
        python = {"pyproject.toml": "[project]\nname='a'\n", "a.py": ""}
        for check in (
            'test -z "$(mutmut results)"',
            "mutmut results | grep -q survived && exit 1",
            "! mutmut results | grep -q survived",
            "if mutmut results | grep -q survived; then exit 1; fi",
            "mutmut export-cicd-stats\njq -e '.survived == 0' mutants/mutmut-cicd-stats.json",
            # The report given by a variable (#843).
            "STATS=mutants/mutmut-cicd-stats.json\nmutmut export-cicd-stats\njq -e '.survived == 0' $STATS",
        ):
            self.assertEqual(_job_advisory("mutmut", python, "mutmut run", check), "", check)
        for check in (
            "mutmut results",
            "mutmut results | tee results.txt",
            "mutmut results | grep -q survived || true",
        ):
            found = _job_advisory("mutmut", python, "mutmut run", check)
            self.assertTrue(found.startswith(REPORTS), (check, found))
        self.assertTrue(_job_advisory("mutmut", python, "mutmut run").startswith(REPORTS))

    def test_muter_counts_with_a_check_of_its_report_in_its_job(self) -> None:
        """Muter exits 0 whatever survives; a check of its JSON report (`--output`, or piped) is the gate."""
        swift = {"Package.swift": "// swift-tools-version:5.9\n", "Sources/App/App.swift": ""}
        check = "jq -e '.numberOfKilledMutants == .totalAppliedMutationOperators'"
        for run, test in (
            ("muter --format json --output muter.json", f"{check} muter.json"),
            ("muter --format json -o reports/muter.json", f"{check} reports/muter.json"),
            ("muter --format json -o muter.json", "./check-muter muter.json"),
            ("set -o pipefail\nmuter --format json | " + check, None),
        ):
            steps = (run,) if test is None else (run, test)
            self.assertEqual(_job_advisory("Muter", swift, *steps), "", steps)
        for steps in (
            ("muter",),
            ("muter --output muter.json", "cat muter.json"),
            ("muter -o a.json", f"{check} b.json"),
        ):
            self.assertTrue(_job_advisory("Muter", swift, *steps).startswith(REPORTS), steps)

    def test_mutmut_2_fails_on_survivors_where_the_project_pins_it(self) -> None:
        """mutmut 2 exits 2 on a survivor (unless --CI); only mutmut 3 needs a check of its results."""
        python = {"pyproject.toml": "[project]\nname='a'\n", "a.py": ""}
        for pinned in (
            {"requirements-dev.txt": "mutmut==2.4.5\n"},
            {"requirements.in": "mutmut==2.4.5\n"},
            {"pyproject.toml": "[project]\nname='a'\n[project.optional-dependencies]\ntest = ['mutmut==2.4.5']\n"},
            {"pyproject.toml": "[project]\nname='a'\n[dependency-groups]\ndev = ['mutmut==2.4.4']\n"},
        ):
            self.assertEqual(_job_advisory("mutmut", {**python, **pinned}, "mutmut run"), "", pinned)
        self.assertEqual(_job_advisory("mutmut", python, "pip install mutmut==2.4.5", "mutmut run"), "")
        for steps in (("pip install mutmut==3.10.0", "mutmut run"), ("pip install mutmut==2.4.5", "mutmut run --CI")):
            self.assertTrue(_job_advisory("mutmut", python, *steps).startswith(REPORTS), steps)
        both = {"requirements.txt": "mutmut==2.4.5\n", "ci/requirements.txt": "mutmut==3.10.0\n"}
        self.assertTrue(_job_advisory("mutmut", {**python, **both}, "mutmut run").startswith(REPORTS))

    def test_a_check_in_another_job_does_not_count(self) -> None:
        python = {"pyproject.toml": "[project]\nname='a'\n", "a.py": ""}
        jobs = {
            "mutate": {"runs-on": "ubuntu-latest", "steps": [{"run": "mutmut run"}]},
            "check": {"runs-on": "ubuntu-latest", "steps": [{"run": 'test -z "$(mutmut results)"'}]},
        }
        [run] = [
            run for run in ci_tool_runs({**python, GITHUB_WORKFLOW: json.dumps({"jobs": jobs})}) if run.tool == "mutmut"
        ]
        self.assertTrue(run.advisory.startswith(REPORTS))

    def test_cosmic_ray_counts_with_cr_rate_failing_over_a_rate_below_100(self) -> None:
        python = {"pyproject.toml": "[project]\nname='a'\n", "a.py": "", "cr.toml": ""}
        run = "cosmic-ray exec cr.toml session.sqlite"
        check = "cr-rate --fail-over 0 session.sqlite"
        self.assertEqual(_job_advisory("cosmic-ray", python, "pip install cosmic-ray", run, check), "")
        for check in ("cr-rate --fail-over 100 session.sqlite", "cr-rate session.sqlite", "./check session.sqlite"):
            self.assertTrue(_job_advisory("cosmic-ray", python, run, check).startswith(REPORTS), check)

    def test_a_masked_run_cannot_fail_whatever_its_gate(self) -> None:
        rust = {"Cargo.toml": "[package]\nname='a'\n", "src/lib.rs": ""}
        self.assertEqual(_job_advisory("cargo-mutants", rust, "cargo mutants || true"), "|| true")
        js = {"index.js": "", "stryker.config.json": '{"thresholds": {"break": 60}}'}
        self.assertEqual(_job_advisory("StrykerJS", js, "npx stryker run || true"), "|| true")


class MutationTestingCheckTests(unittest.TestCase):
    def _result(self, files: dict[str, str], workflow: dict[str, object] | None = None) -> Result:
        with temp_project(files if workflow is None else {**files, GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            return mutation_testing.run(make_context(root))

    def test_a_gated_run_passes(self) -> None:
        files = {"index.js": "", "stryker.config.json": '{"thresholds": {"break": 60}}'}
        result = self._result({**files, **github_job("ubuntu-latest", "npx stryker run")})
        self.assertEqual(result.status, Status.PASS, result)

    def test_a_report_only_run_fails_with_the_tool_s_recipe(self) -> None:
        files = {"index.js": "", "stryker.config.json": "{}"}
        result = self._result({**files, **github_job("ubuntu-latest", "npx stryker run")})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertEqual(result.message, "StrykerJS only reports surviving mutants: no thresholds.break set")
        self.assertIn(gate_table("StrykerJS")["hint"], result.details)

    def test_a_scheduled_report_only_run_still_fails(self) -> None:
        """A schedule counts fully for mutation testing (section 5), but only for a run that can fail."""
        python = {"pyproject.toml": "[project]\nname='a'\n", "a.py": ""}
        steps = [{"run": "mutmut run"}]
        workflow: dict[str, object] = {
            "on": {"schedule": [{"cron": "0 3 * * 6"}]},
            "jobs": {"m": {"runs-on": "ubuntu-latest", "steps": steps}},
        }
        result = self._result(python, workflow)
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn(gate_table("mutmut")["hint"], result.details)
        steps.append({"run": 'test -z "$(mutmut results)"'})
        self.assertEqual(self._result(python, workflow).status, Status.PASS)

    def test_every_tool_has_a_recipe(self) -> None:
        for tool in (
            STRYKER_JS,
            STRYKER_NET,
            PIT,
            INFECTION,
            GREMLINS,
            GO_MUTESTING,
            MUTMUT,
            COSMIC_RAY,
            MUTATEST,
            CARGO_MUTANTS,
            MUTANT,
            MULL,
            DEXTOOL,
            MUTER,
        ):
            self.assertTrue(gate_table(tool.name).get("hint"), tool.name)
