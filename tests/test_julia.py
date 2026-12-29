"""The Julia profile's rules, judged by the generic checks in the Julia package and Julia sources layouts."""

from __future__ import annotations

import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.compiler_warnings import compiler_warnings
from emptyproof.checks.coverage import coverage
from emptyproof.checks.platform_matrix import platform_matrix
from emptyproof.checks.security_scanning import security_scanning
from emptyproof.checks.tests_run import tests_run
from emptyproof.checks.type_checking import type_checking
from emptyproof.checks.vcs_ignore import vcs_ignore
from emptyproof.checks.warnings_as_errors import warnings_as_errors
from emptyproof.core import Check, Result, Status
from emptyproof.ecosystems.julia import JULIA_ECOSYSTEM, julia_code
from emptyproof.facts import Command, Unknown
from emptyproof.facts.dependencies import Locked
from tests.support import (
    GITHUB_WORKFLOW,
    ci,
    command,
    github_action,
    github_job,
    github_steps,
    make_context,
    run_as,
    temp_project,
    uses,
    workflow_steps,
)

JULIA = frozenset({"Julia"})
TESTS = {"test/runtests.jl": 'using Test\n@testset "Shop" begin\n    @test 1 + 1 == 2\nend\n'}
PKG_TEST = "julia --project -e 'using Pkg; Pkg.test()'"
JULIA_MATRIX = """\
    jobs:
      test:
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-latest, macos-latest]
            version: ["lts", "1", "pre"]
        steps:
          - uses: julia-actions/setup-julia@v3
            with:
              version: ${{ matrix.version }}
          - uses: julia-actions/julia-runtest@v1
    """


class RecognitionTests(unittest.TestCase):
    def test_a_project_toml_naming_a_package_is_pkgs(self) -> None:
        with temp_project({"Project.toml": 'name = "Shop"\nuuid = "x"\n', "src/Shop.jl": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.build_systems), (JULIA, frozenset({"Pkg"})))
        with temp_project({"Project.toml": '[deps]\nJSON = "682c06a0-de6a-54ab-a142-c8b1cf79cde6"\n'}) as root:
            self.assertEqual(make_context(root).structure.build_systems, frozenset({"Pkg"}))
        with temp_project({"Project.toml": "# a settings file of some other tool\nkey = 1\n"}) as root:
            self.assertEqual(make_context(root).structure.languages, frozenset())

    def test_julia_code_of_a_command(self) -> None:
        self.assertEqual(julia_code(command(PKG_TEST)), "using Pkg; Pkg.test()")
        self.assertEqual(julia_code(command("julia --color=yes -E '1 + 1' --eval 'exit()'")), "1 + 1\nexit()")
        self.assertEqual(julia_code(command("julia --project test/runtests.jl")), "test/runtests.jl")
        self.assertEqual(julia_code(command("juliaup add lts")), "")

    def test_ci_usage(self) -> None:
        for text in (PKG_TEST, "uses: julia-actions/julia-buildpkg@v1", "juliaup add 1.10"):
            with self.subTest(text=text):
                self.assertTrue(uses(JULIA_ECOSYSTEM, text))
        self.assertFalse(uses(JULIA_ECOSYSTEM, "npm test"))


class UnparsableProjectTests(unittest.TestCase):
    def test_a_project_toml_that_does_not_parse_is_unknown_not_unlocked(self) -> None:
        files = {"Project.toml": 'name = "Shop"\n[deps\nJSON = "x"\n', "src/Shop.jl": ""}
        with temp_project(files) as root:
            facts = make_context(root).facts
        unknown = [(fact.subject, fact.origin.path, fact.hides) for fact in facts.of(Unknown)]
        self.assertEqual(unknown, [("the Pkg settings", "Project.toml", "settings")])
        self.assertEqual(list(facts.of(Locked)), [])


class JuliaTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, JULIA_ECOSYSTEM)

    def test_pkg_test_runs_the_tests(self) -> None:
        for files in (
            ci(PKG_TEST),
            ci("julia --project test/runtests.jl"),
            github_action("julia-actions/julia-runtest@v1"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(tests_run, {**TESTS, **files}).status, Status.PASS)
        script = workflow_steps({"run": "using Pkg\nPkg.test(coverage=true)\n", "shell": "julia --color=yes {0}"})
        self.assertEqual(self._run(tests_run, {**TESTS, **script}).status, Status.PASS)
        self.assertEqual(
            self._run(tests_run, {**TESTS, **ci("julia --project -e 'using Pkg; Pkg.build()'")}).status, Status.FAIL
        )
        self.assertEqual(self._run(tests_run, ci(PKG_TEST)).status, Status.FAIL)

    def test_code_coverage_counts_lines(self) -> None:
        measured = (
            Status.FAIL,
            "line coverage is measured with julia --code-coverage, but no threshold fails CI when it falls",
        )
        for files in (
            ci("julia --code-coverage=user --project -e 'using Pkg; Pkg.test()'"),
            ci("julia --project -e 'using Pkg; Pkg.test(coverage=true)'"),
            github_action("julia-actions/julia-runtest@v1"),
            github_action("julia-actions/julia-processcoverage@v1"),
        ):
            with self.subTest(files=files):
                result = self._run(coverage, files)
                self.assertEqual((result.status, result.message), measured)
        self.assertEqual(
            self._run(coverage, github_action("julia-actions/julia-runtest@v1", coverage="false")).status, Status.FAIL
        )
        self.assertEqual(self._run(coverage, ci(PKG_TEST)).status, Status.FAIL)

    def test_aqua_in_the_tests_is_the_warning_set(self) -> None:
        aqua = {"test/runtests.jl": "using Aqua\nAqua.test_all(Shop)\n"}
        self.assertEqual(
            self._run(compiler_warnings, aqua), Result.passed("strict Aqua.jl checks are enabled: Aqua.test_all")
        )
        some = {"test/quality.jl": "Aqua.test_ambiguities(Shop)\n"}
        self.assertEqual(self._run(compiler_warnings, some).status, Status.PASS)
        self.assertEqual(self._run(compiler_warnings, TESTS).status, Status.FAIL)

    def test_deprecations_are_errors_with_depwarn(self) -> None:
        passed = Result.passed("warnings are treated as errors with --depwarn=error")
        self.assertEqual(self._run(warnings_as_errors, ci("julia --depwarn=error -e 'using Pkg; Pkg.test()'")), passed)
        self.assertEqual(
            self._run(warnings_as_errors, github_action("julia-actions/julia-runtest@v1", depwarn="error")), passed
        )
        self.assertEqual(
            self._run(warnings_as_errors, github_action("julia-actions/julia-runtest@v1")).status, Status.FAIL
        )

    def test_jet_type_checks_when_the_tests_call_it(self) -> None:
        jet = {"test/runtests.jl": "using JET\nJET.test_package(Shop; target_defined_modules = true)\n"}
        self.assertEqual(self._run(type_checking, {**jet, **ci(PKG_TEST)}).message, "JET.jl runs")
        self.assertEqual(self._run(type_checking, jet).status, Status.FAIL)
        self.assertEqual(self._run(type_checking, {**TESTS, **ci(PKG_TEST)}).status, Status.FAIL)

    def test_a_check_in_dead_code_or_a_comment_is_not_called(self) -> None:
        """Code under `if false` never runs, and a comment is no code (upstream #476)."""
        dead = (
            "using Test\nif false\n    for x in 1:2\n        Aqua.test_all(Shop)\n    end\n"
            "    JET.test_package(Shop)\nend\n@test true\n"
        )
        for text in (dead, "# Aqua.test_all(Shop)\n#= JET.test_package(Shop) =#\n"):
            with self.subTest(text=text):
                files = {"test/runtests.jl": text, **ci(PKG_TEST)}
                self.assertEqual(self._run(compiler_warnings, files).status, Status.FAIL)
                self.assertEqual(self._run(type_checking, files).status, Status.FAIL)
        live = {"test/runtests.jl": 'if false\n    x = "end"\nend\nAqua.test_all(Shop)  # all of it\n'}
        self.assertEqual(self._run(compiler_warnings, live).status, Status.PASS)

    def test_juliaformatter_checks_when_the_script_fails_on_changes(self) -> None:
        checking = "julia -e 'using JuliaFormatter; format(\".\") || exit(1)'"
        self.assertEqual(
            self._run(code_formatting, ci(checking)), Result.passed("CI enforces the JuliaFormatter style")
        )
        self.assertEqual(self._run(code_formatting, github_action("julia-actions/julia-format@v4")).status, Status.PASS)
        styled = {".JuliaFormatter.toml": 'style = "blue"\n', **ci(checking)}
        self.assertEqual(
            self._run(code_formatting, styled).message, ".JuliaFormatter.toml is defined and CI runs JuliaFormatter"
        )
        rewriting = ci("julia -e 'using JuliaFormatter; format(\".\")'")
        self.assertEqual(self._run(code_formatting, rewriting).status, Status.FAIL)
        enforced = ci("julia -e 'using JuliaFormatter; format(\".\")'", "git diff --exit-code")
        self.assertEqual(self._run(code_formatting, enforced).status, Status.PASS)

    def test_runic(self) -> None:
        self.assertEqual(
            self._run(code_formatting, ci("runic --check .")), Result.passed("CI enforces the Runic style")
        )
        self.assertEqual(self._run(code_formatting, ci("julia -m Runic --check .")).status, Status.PASS)
        self.assertEqual(self._run(code_formatting, github_action("fredrikekre/runic-action@v1")).status, Status.PASS)
        self.assertEqual(
            self._run(code_formatting, github_action("fredrikekre/runic-action@v1", format_files="true")).status,
            Status.FAIL,
        )
        self.assertEqual(self._run(code_formatting, ci("runic --inplace .")).status, Status.FAIL)

    def test_semgrep_reads_julia_and_codeql_does_not(self) -> None:
        semgrep = self._run(security_scanning, ci("pipx run semgrep scan --config auto --error ."))
        self.assertEqual(semgrep.status, Status.PASS)
        self.assertEqual(
            self._run(security_scanning, github_steps("uses: github/codeql-action/analyze@v3")).status, Status.FAIL
        )

    def test_coverage_and_allocation_files_must_be_ignored(self) -> None:
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.jl.cov\n*.jl.*.cov\n*.jl.mem\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.cov\n*.mem\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.jl.cov\n"}).status, Status.WARN)

    def test_the_platform_matrix_counts_julia_versions(self) -> None:
        result = self._run(platform_matrix, {GITHUB_WORKFLOW: JULIA_MATRIX})
        self.assertIn("3 Julia versions (1, lts, pre)", result.message)
        for files, version in (
            (ci("docker run julia:1.10 julia -e 'using Pkg; Pkg.test()'"), "1.10"),
            (ci("juliaup add 1.11", PKG_TEST), "1.11"),
            (ci(PKG_TEST), "default"),
        ):
            with self.subTest(files=files):
                self.assertIn(f"1 Julia version ({version})", self._run(platform_matrix, files).message)
        # An input called `version` names a Julia version under setup-julia only.
        other = workflow_steps({"uses": "fortran-lang/setup-fortran@v1", "with": {"version": "14"}}, {"run": PKG_TEST})
        self.assertIn("1 Julia version (default)", self._run(platform_matrix, other).message)


class JllTests(unittest.TestCase):
    def test_a_jll_wrappers_command_in_julia_code_runs_its_program(self) -> None:
        """A `julia -e` one-liner running Biome through biome_jll, exiting with its status, is a `biome check` run
        (#267)."""
        check = (
            "julia --project=@biome -e "
            "'using biome_jll; exit(run(ignorestatus(`$(biome_jll.biome()) check`)).exitcode)'"
        )
        files = {
            "package.json": '{"name": "assets"}\n',
            "assets/app.js": "",
            "biome.jsonc": "{}\n",
            **github_job("ubuntu-latest", check),
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        launched = [fact.argv for fact in facts.of(Command) if fact.argv[:1] == ("biome",)]
        self.assertEqual(launched, [("biome", "check")])

    def test_a_command_julia_code_runs_is_run(self) -> None:
        """``run(`npm run test`)`` inside a `julia -e` script runs the command (#230); a backtick command only built
        is not run."""
        code = "julia -e 'import Pluto\nserver = Pluto.run!(s)\nrun(`npm run test`)\nclose(server)'"
        built = "julia -e 'cmd = `npm publish`; println(cmd)'"
        files = {"Project.toml": 'name = "P"\n', "package.json": '{"scripts": {"test": "jest --verbose"}}\n'}
        with temp_project({**files, **github_job("ubuntu-latest", code, built)}) as root:
            facts = make_context(root).facts
        launched = [fact.argv for fact in facts.of(Command) if fact.argv[:1] in (("npm",), ("jest",))]
        self.assertEqual(launched, [("npm", "run", "test"), ("jest", "--verbose")])
