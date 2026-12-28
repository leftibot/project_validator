"""The JavaScript profile's rules, judged by the generic checks in every JavaScript project layout."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.committed_artifacts import committed_artifacts
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.coverage import coverage
from project_validator.checks.dependency_audit import dependency_audit
from project_validator.checks.dependency_management import dependency_management
from project_validator.checks.function_limits import function_limits
from project_validator.checks.license import license_
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.security_scanning import security_scanning
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.type_checking import type_checking
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from project_validator.ecosystems.javascript import (
    JAVASCRIPT_ECOSYSTEM,
    JS_PACKAGE_MANAGER,
    NODE_MODULES,
    WARNINGS_AS_ERRORS,
    _instrumenter,
    _typecheck_patterns,
)
from project_validator.facts import Command, Facts, Origin, Setting, Unknown
from project_validator.facts.coverage import Granularity, reported
from project_validator.facts.local import LOCAL
from project_validator.facts.tools import ToolRun
from tests.support import (
    GITHUB_WORKFLOW,
    checked_with_steps,
    ci,
    github_job,
    make_context,
    run_as,
    run_in_layout,
    temp_project,
)
from tests.support import command as one_command

UNGATED = ", but no threshold fails CI when it falls"
# How the JavaScript tools gate branch coverage (upstream #741): the tool that measures here, else each of them.
_THRESHOLDS = {
    "c8": "c8 --check-coverage --branches",
    "nyc": "nyc --check-coverage --branches",
    "Jest": "Jest coverageThreshold.global.branches",
    "Vitest": "Vitest coverage.thresholds.branches",
}


def _ungated(tool: str) -> Result:
    """The result of `tool`'s coverage with no threshold; deno test only measures it."""
    if tool == "deno test":
        message = f"branch coverage is measured with deno test{UNGATED}"
        return Result.failed(message, _REPORT_HINT, _gate_hint(tool), cause="report-only")
    return Result.failed(f"branch coverage is reported with {tool}{UNGATED}", _gate_hint(tool), cause="report-only")


def _gate_hint(tool: str) -> str:
    ways = _THRESHOLDS.get(tool) or ", ".join(_THRESHOLDS.values())
    return f"fail CI when branch coverage falls below a threshold ({ways}, a Codecov status target)"


_REPORT_HINT = "consider reporting branch coverage where it can be seen (a report CI publishes, a coverage service)"
_JEST_COVERAGE = {"jest.config.js": "export default { collectCoverage: true };\n"}
_VITEST_COVERAGE = {"vitest.config.ts": "test: { coverage: { provider: 'v8', enabled: true } }\n"}
TYPE_HINT = "consider running a type checker in CI: tsc --noEmit or deno check"
STRICT_HINT = (
    'consider enabling strict mode: "strict": true in the compilerOptions of tsconfig.json or deno check '
    "(strict by default)"
)

STRICT_TSCONFIG = {"tsconfig.json": '{\n  // checked strictly\n  "compilerOptions": {"strict": true,},\n}\n'}


def _labelled(path: str, message: str) -> str:
    """`message` as a project whose `path` adds TypeScript beside its JavaScript says it (#738)."""
    return f"JavaScript and TypeScript: {message}" if path.endswith(".ts") else message


def _package(**fields: object) -> dict[str, str]:
    return {"package.json": json.dumps(fields)}


def _scripts(**scripts: str) -> dict[str, str]:
    return _package(main="index.js", scripts=scripts)


class RecognitionTests(unittest.TestCase):
    def _languages(self, files: dict[str, str]) -> frozenset[str]:
        with temp_project(files) as root:
            return make_context(root).structure.languages

    # package.json is the tooling of projects in many languages.
    def test_a_package_json_alone_is_not_a_javascript_project(self) -> None:
        self.assertEqual(self._languages({"package.json": '{"devDependencies": {"jscpd": "4"}}'}), frozenset())
        self.assertEqual(self._languages({"package.json": "not json"}), frozenset())

    def test_a_package_with_entry_points_or_sources_is(self) -> None:
        for files in (_package(bin={"app": "cli.js"}), {"package.json": "{}", "src/app.mjs": ""}):
            with self.subTest(files=files):
                self.assertEqual(self._languages(files), frozenset({"JavaScript"}))
        self.assertEqual(self._languages({"deno.jsonc": "{}"}), frozenset({"TypeScript"}))
        self.assertEqual(self._languages({"app.tsx": ""}), frozenset({"TypeScript"}))

    def test_sources_in_node_modules_do_not_count(self) -> None:
        self.assertEqual(self._languages({"node_modules/left-pad/index.js": ""}), frozenset())


class JavaScriptTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, JAVASCRIPT_ECOSYSTEM)

    def test_formatting_is_enforced_by_any_formatter_in_ci_or_a_script_it_runs(self) -> None:
        for files in (
            ci("npx prettier --check ."),
            ci("biome ci"),
            ci("deno fmt --check"),
            ci("dprint check"),
            ci("pnpm exec oxfmt --check"),
            {**_scripts(fmt="oxfmt"), **ci("pnpm fmt", "git diff --exit-code")},
            {**_scripts(fmt="prettier -c ."), **ci("pnpm fmt")},
            {**_scripts(check="npm run fmt", fmt="prettier -l ."), **ci("yarn run check")},
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(code_formatting, files).status, Status.PASS)
        self.assertEqual(self._run(code_formatting, ci("npx prettier --write .")).status, Status.FAIL)
        # A script CI never runs enforces nothing.
        self.assertEqual(self._run(code_formatting, _scripts(fmt="prettier --check .")).status, Status.FAIL)

    def test_a_formatter_configuration_without_ci_fails(self) -> None:
        for files in ({".prettierrc.json": "{}"}, _package(main="index.js", prettier={})):
            with self.subTest(files=files):
                self.assertEqual(self._run(code_formatting, files).status, Status.FAIL)

    def test_scripts_run_their_pre_and_post_scripts_and_deno_tasks(self) -> None:
        pre = {**_scripts(pretest="prettier --check .", test="node --test"), **ci("npm t")}
        self.assertEqual(self._run(code_formatting, pre).status, Status.PASS)
        deno = {"deno.json": '{"tasks": {"fmt": "deno fmt --check"}}', **ci("deno task fmt")}
        self.assertEqual(self._run(code_formatting, deno).status, Status.PASS)
        loop = {**_scripts(a="npm run b", b="npm run a"), **ci("npm run a")}
        self.assertEqual(self._run(code_formatting, loop).status, Status.FAIL)

    def test_tests_are_test_and_spec_files(self) -> None:
        for path in ("src/app.test.ts", "app.spec.jsx", "lib/app_test.mjs", "src/__tests__/app.js"):
            with self.subTest(path=path):
                result = self._run(tests_run, {path: "", **ci("npx vitest run")})
                found = "*.test.*, *.spec.*, __tests__/ or test/ files: 1 file, run by a JavaScript test runner"
                self.assertEqual((result.status, result.message), (Status.PASS, _labelled(path, found)))
        for path in ("src/latest.js", "test.md", "app.test.py"):
            with self.subTest(path=path):
                self.assertEqual(self._run(tests_run, {path: ""}).status, Status.FAIL)

    def test_ci_must_run_the_tests(self) -> None:
        self.assertEqual(self._run(tests_run, {"a.test.js": ""}).status, Status.FAIL)
        scripts = _scripts(test="vitest run")
        for command in ("npm test", "pnpm test", "node --experimental-strip-types --test", "bun test", "jest"):
            with self.subTest(command=command):
                files = {"a.test.js": "", **scripts, **ci(command)}
                self.assertEqual(self._run(tests_run, files).status, Status.PASS)

    def test_qunit_and_vite_plus_run_the_tests(self) -> None:
        """`qunit test/` and Vite+'s `vp test --run` run the tests (upstream #482); `vp build` does not."""
        for scripts, command in (
            (_scripts(test="qunit test/"), "npm test"),
            ({}, "pnpm exec vp test --run --shard=1/2"),
        ):
            with self.subTest(command=command):
                files = {"test/arrays.js": "QUnit.test('x', () => { expect(1).toBe(1) });\n", **scripts, **ci(command)}
                self.assertEqual(self._run(tests_run, files).status, Status.PASS)
        self.assertEqual(self._run(tests_run, {"a.test.js": "", **ci("vp build")}).status, Status.FAIL)

    def test_coverage_is_found_in_what_ci_runs_and_the_runner_settings_it_reads(self) -> None:
        """Measured with no threshold, it is report-only."""
        cases = (
            ("c8", ci("npx --yes c8 node --test")),
            ("nyc", _scripts(test="nyc mocha") | ci("npm test")),
            ("Jest", _JEST_COVERAGE | ci("pnpm exec jest")),
            ("Jest", _package(main="index.js", jest={"collectCoverage": True}) | ci("npx jest")),
            ("Vitest", _VITEST_COVERAGE | _scripts(test="vitest run") | ci("npm test")),
            # The option reaches the script as an argument (upstream #736).
            ("Vitest", _scripts(unit="vitest run tests") | ci("npm run unit -- --coverage")),
            ("deno test", ci("deno test --coverage=cov")),
            ("node --test", ci("node --test --experimental-test-coverage")),
        )
        for tool, files in cases:
            with self.subTest(tool=tool):
                expected = _ungated(tool)
                found = self._run(coverage, files)
                typed = any(path.endswith(".ts") for path in files)
                self.assertEqual(
                    (found.status, found.message),
                    (expected.status, _labelled(".ts" if typed else "", expected.message)),
                )

    def test_runner_coverage_settings_count_only_where_ci_runs_the_runner(self) -> None:
        """A runner's settings count only where CI runs it; Bun counts lines."""
        for files in (
            _JEST_COVERAGE,
            _VITEST_COVERAGE | ci("npx jest"),
            ci("npx vitest run", "git checkout c8a1b2"),
            ci("bun test --coverage"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(coverage, files).status, Status.FAIL)

    def test_a_jest_coverage_threshold_gates_what_its_global_numbers_name(self) -> None:
        """Jest fails under `coverageThreshold` (upstream #796): a positive number is the least percentage, a
        negative one the most uncovered items."""
        after_a_path = (
            "{\n    './src/': { branches: 50 },\n    global: {\n      lines: 80,\n      branches: -10,\n    },\n  }"
        )
        gated = {
            "jest.config.js": "module.exports = { coverageThreshold: { global: { branches: 90 } } };\n",
            "jest.config.ts": f"export default {{\n  coverageThreshold: {after_a_path},\n}};\n",
            "jest.config.json": '{"coverageThreshold": {"global": {"branches": 90}}}\n',
        }
        passed = Result.passed("branch coverage is gated with Jest")
        for path, text in gated.items():
            with self.subTest(path=path):
                found = self._run(coverage, {path: text} | ci("npx jest --coverage"))
                self.assertEqual((found.status, found.message), (passed.status, _labelled(path, passed.message)))
        packaged = _package(jest={"collectCoverage": True, "coverageThreshold": {"global": {"branches": 90}}})
        self.assertEqual(self._run(coverage, packaged | ci("npx jest")), passed)
        # Lines alone: enforced, but not branch coverage.
        lines = {"jest.config.js": "module.exports = { coverageThreshold: { global: { lines: 80 } } };\n"}
        self.assertEqual(self._run(coverage, lines | ci("npx jest --coverage")).status, Status.WARN)

    def test_a_jest_threshold_of_zero_or_for_some_files_alone_gates_nothing(self) -> None:
        ungated = Result.failed(
            f"branch coverage is reported with Jest{UNGATED}", _gate_hint("Jest"), cause="report-only"
        )
        for_a_path = "module.exports = { coverageThreshold: { './src/': { branches: 90 } } };\n"
        self.assertEqual(self._run(coverage, {"jest.config.js": for_a_path} | ci("npx jest --coverage")), ungated)
        other = "module.exports = { coverageThreshold: {}, thresholds: { global: { branches: 90 } } };\n"
        self.assertEqual(self._run(coverage, {"jest.config.js": other} | ci("npx jest --coverage")), ungated)
        for zero in ("0", "0.0", "0 "):
            with self.subTest(zero=zero):
                config = (
                    f"module.exports = {{ coverageThreshold: {{ global: {{ branches: {zero}, lines: {zero}}} }} }};\n"
                )
                result = self._run(coverage, {"jest.config.js": config} | ci("npx jest --coverage"))
                why = "Jest's threshold fails no run (coverage.thresholds of 0 or off in jest.config.js)"
                self.assertEqual(
                    result,
                    Result.failed(
                        f"branch coverage is reported with Jest{UNGATED}",
                        _gate_hint("Jest"),
                        f"{why}: in place but not enforced",
                        cause="cant-fail",
                    ),
                )

    def test_c8_and_nyc_gate_on_the_thresholds_check_coverage_is_given(self) -> None:
        gated = {
            "npx c8 --check-coverage --branches 80 node --test": "branch coverage is gated with c8",
            "npx nyc --check-coverage --lines 90 --branches 80 mocha": "branch coverage is gated with nyc",
        }
        for line, message in gated.items():
            with self.subTest(line=line):
                self.assertEqual(self._run(coverage, ci(line)), Result.passed(message))
        # Without `--branches`, `--check-coverage` fails on lines alone (nyc's default threshold): enforced lines.
        lines = self._run(coverage, ci("npx c8 --check-coverage node --test"))
        self.assertEqual(lines.status, Status.WARN, lines)
        # A threshold that is no number is not known (#812).
        unread = self._run(coverage, ci("npx c8 --check-coverage --branches $MIN node --test"))
        self.assertEqual(unread.status, Status.UNKNOWN, unread)

    def test_c8_s_claim_built_in_the_test_reads_its_thresholds(self) -> None:
        """`_instrumenter` called in the test, so each of its mutants is in force (#812)."""
        c8 = _instrumenter("c8")
        both = (Granularity.LINE, Granularity.BRANCH)
        cases = {
            "c8 node --test": reported(*both),
            "c8 --check-coverage node --test": reported(*both, gated=(Granularity.LINE,)),
            "c8 --check-coverage --branches 80 --lines 0 node": reported(
                *both, gated=(Granularity.BRANCH,), ungated="--lines=0"
            ),
            "c8 --check-coverage --branches $MIN node": reported(*both, unread="--branches=$MIN"),
            "c8 --check-coverage --lines 0 node": reported(*both, ungated="--lines=0"),
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(c8(one_command(line), Facts()), expected)
        self.assertIsNone(c8(one_command("nyc --check-coverage node"), Facts()))

    def test_a_package_manager_runs_the_binary_a_name_that_is_no_script_names(self) -> None:
        """`yarn c8 yarn test` runs the c8 binary when there is no c8 script, then the test script (upstream #188)."""
        files = {**_package(scripts={"test": "node --test"}), **ci("yarn c8 yarn test")}
        self.assertEqual(
            self._run(coverage, files),
            Result.failed(f"branch coverage is reported with c8{UNGATED}", _gate_hint("c8"), cause="report-only"),
        )
        script = {**_package(scripts={"c8": "echo nothing"}), **ci("yarn c8")}
        self.assertEqual(self._run(coverage, script).status, Status.FAIL)

    def test_linter_running_in_another_unit_is_not_reported_as_idle(self) -> None:
        files = {
            "package.json": '{"name":"example"}',
            "lib/app.js": "export const x = 1;",
            "gen/package.json": '{"name":"gen"}',
            "gen/make.js": "export const y = 1;",
            "eslint.config.js": "export default [];",
        }
        result = checked_with_steps(compiler_warnings, files, "npx eslint lib")
        self.assertIs(result.status, Status.FAIL)
        self.assertIn("gen: eslint is found but reaches none of the JavaScript files in gen", result.details)
        self.assertNotIn("gen: eslint is configured (eslint.config.js) but does not run", result.details)

    def test_one_linter_is_enough(self) -> None:
        # oxlint is one too (#248).
        for command, linter in (
            ("npx eslint .", "eslint"),
            ("biome ci", "biome lint"),
            ("deno lint", "deno lint"),
            ("oxlint .", "oxlint"),
        ):
            with self.subTest(command=command):
                result = self._run(compiler_warnings, ci(command))
                self.assertEqual(result, Result.passed(f"strict JavaScript linters are enabled: {linter}"))
        result = self._run(compiler_warnings, ci("npm ci"))
        hint = "run eslint (or biome lint, deno lint or oxlint) in CI"
        self.assertEqual(result, Result.failed("no JavaScript linters found; enable at least eslint", hint))
        # A linter configured but never run says so, as static-analysis does (upstream #248).
        configured = self._run(compiler_warnings, {".eslintrc.cjs": "module.exports = {};\n", **ci("npm ci")})
        self.assertEqual(
            configured,
            Result.failed(
                "no JavaScript linters found; enable at least eslint",
                hint,
                "eslint is configured (.eslintrc.cjs) but does not run",
            ),
        )

    def test_a_biome_run_that_only_formats_is_no_linter(self) -> None:
        """biome's formatter and its linter share a name (upstream #762)."""
        hint = "run eslint (or biome lint, deno lint or oxlint) in CI"
        missing = Result.failed("no JavaScript linters found; enable at least eslint", hint)
        for command in ("npx biome format .", "npx biome format --write ."):
            with self.subTest(command=command):
                self.assertEqual(self._run(compiler_warnings, {"biome.json": "{}", **ci(command)}), missing)

    def test_a_linter_that_cannot_fail_ci_is_named_whichever_it_is(self) -> None:
        """eslint is suggested only when no linter runs at all (upstream #795)."""
        hint = "run eslint (or biome lint, deno lint or oxlint) in CI"
        advice = "remove `|| true` so that its failure fails CI"
        for command, linter in (
            ("npx eslint .", "eslint"),
            ("npx biome lint .", "biome lint"),
            ("npx oxlint .", "oxlint"),
            ("deno lint", "deno lint"),
        ):
            with self.subTest(command=command):
                result = self._run(compiler_warnings, ci(f"{command} || true"))
                named = f"{linter} runs in CI but cannot fail it (|| true)"
                self.assertEqual(
                    result, Result.failed(f"{linter} cannot fail CI (|| true)", hint, named, advice, cause="cant-fail")
                )

    def test_a_lint_warning_must_fail_ci(self) -> None:
        passing = ("eslint --max-warnings=0 .", "biome lint --error-on-warnings", "biome ci", "deno lint")
        for command in (*passing, "oxlint --deny-warnings ."):
            with self.subTest(command=command):
                self.assertEqual(self._run(warnings_as_errors, ci(command)).status, Status.PASS)
        for command in ("eslint .", "eslint --max-warnings 10 .", "biome lint", "oxlint ."):
            with self.subTest(command=command):
                self.assertEqual(self._run(warnings_as_errors, ci(command)).status, Status.FAIL)

    def test_standard_lints_and_checks_the_formatting(self) -> None:
        # standard is ESLint with its own rules, formatting rules among them (upstream #486).
        files = {**_scripts(lint="standard"), **ci("npm run lint")}
        self.assertEqual(self._run(code_formatting, files).status, Status.PASS)
        linted = Result.passed("strict JavaScript linters are enabled: standard")
        self.assertEqual(self._run(compiler_warnings, files), linted)
        self.assertEqual(self._run(static_analysis, files), Result.passed("standard runs"))
        fixed = {**_scripts(lint="standard --fix"), **ci("npm run lint")}
        self.assertEqual(self._run(code_formatting, fixed).status, Status.FAIL)
        self.assertEqual(self._run(compiler_warnings, ci("echo standard")).status, Status.FAIL)

    def test_standard_fails_on_its_errors_but_not_its_transition_warnings(self) -> None:
        """standard fails on every error, but a rule in its transition period only warns: the core, not the rest
        (docs/rules.md section 2; #907)."""
        result = self._run(warnings_as_errors, {**_scripts(lint="standard"), **ci("npm run lint")})
        message = "only the core of warnings as errors: errors fail CI with standard, not every warning"
        hint = WARNINGS_AS_ERRORS.words.hint
        self.assertEqual(result, Result.warned(message, hint, cause="core-only"))
        both = {**_scripts(lint="standard && eslint --max-warnings 0 ."), **ci("npm run lint")}
        self.assertEqual(self._run(warnings_as_errors, both).status, Status.PASS)
        self.assertEqual(self._run(warnings_as_errors, ci("echo standard")).status, Status.FAIL)

    def test_vite_plus_runs_oxfmt_and_oxlint(self) -> None:
        # Vite+'s `vp check`, `vp lint` and `vp fmt --check` (upstream #486).
        for command in ("vp check", "vp fmt --check src", "pnpm exec vp check"):
            with self.subTest(command=command):
                self.assertEqual(self._run(code_formatting, ci(command)).status, Status.PASS)
        for command in ("vp fmt src", "vp check --fix"):
            with self.subTest(command=command):
                self.assertEqual(self._run(code_formatting, ci(command)).status, Status.FAIL)
        for command in ("vp check", "vp lint ."):
            with self.subTest(command=command):
                linted = Result.passed("strict JavaScript linters are enabled: oxlint")
                self.assertEqual(self._run(compiler_warnings, ci(command)), linted)

    def test_package_manager_audits_count_but_not_signature_checks(self) -> None:
        declared = _package(dependencies={"left-pad": "1.3.0"})
        for command in ("npm audit --omit=dev", "pnpm audit", "yarn npm audit", "bun audit", "osv-scanner ."):
            with self.subTest(command=command):
                self.assertEqual(self._run(dependency_audit, {**declared, **ci(command)}).status, Status.PASS)
        self.assertEqual(self._run(dependency_audit, {**declared, **ci("npm audit signatures")}).status, Status.FAIL)


class FunctionLimitTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_as(self, function_limits, files, JAVASCRIPT_ECOSYSTEM)

    def test_eslint_max_lines_per_function_limits_functions_when_eslint_runs(self) -> None:
        config = {"eslint.config.js": 'export default [{ rules: { "max-lines-per-function": ["error", 40] } }];\n'}
        expected = Result.passed("function length is limited with eslint's max-lines-per-function (eslint.config.js)")
        self.assertEqual(self._run({**config, **ci("npx eslint .")}), expected)
        warned = "eslint.config.js limits function length, but CI does not run eslint's max-lines-per-function"
        self.assertEqual(self._run(config).message, warned)

    def test_a_disabled_rule_limits_nothing(self) -> None:
        for setting in ('"off"', "0", '["off"]'):
            with self.subTest(setting=setting):
                config = {".eslintrc.json": f'{{"rules": {{"max-lines-per-function": {setting}}}}}'}
                result = self._run({**config, **ci("eslint .")})
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("max-lines-per-function", result.message)


class StaticAnalysisTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, JAVASCRIPT_ECOSYSTEM)

    def test_a_linter_is_the_static_analyzer(self) -> None:
        files = {"eslint.config.js": "export default [];\n", **_scripts(lint="eslint ."), **ci("npm run lint")}
        self.assertEqual(self._run(static_analysis, files), Result.passed("eslint (eslint.config.js) runs"))
        warned = run_in_layout(self, "npm JavaScript", static_analysis, {"biome.json": "{}"})
        self.assertEqual(warned.message, "biome is configured (biome.json) but does not run")

    def test_security_lints_are_a_plugin_or_semgrep_rules(self) -> None:
        plugin = {"eslint.config.mjs": 'import security from "eslint-plugin-security";\n'}
        for files in ({**plugin, **ci("npx eslint .")}, ci("semgrep scan --config p/typescript --error")):
            with self.subTest(files=files):
                self.assertEqual(run_in_layout(self, "npm JavaScript", security_scanning, files).status, Status.PASS)
        # The plugin finds problems where CI runs eslint.
        self.assertEqual(run_in_layout(self, "npm JavaScript", security_scanning, plugin).status, Status.FAIL)


class TypeCheckingTests(unittest.TestCase):
    def _npm(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "npm TypeScript", type_checking, files)

    def _deno(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "Deno TypeScript", type_checking, files)

    def test_tsc_type_checks_and_strict_mode_is_the_bonus(self) -> None:
        typecheck = {**_scripts(typecheck="tsc --noEmit"), **ci("pnpm typecheck")}
        expected = "tsc (tsconfig.json) runs; strict mode bonus: tsc (tsconfig.json)"
        self.assertEqual(self._npm({**STRICT_TSCONFIG, **typecheck}), Result.passed(expected))

    def test_the_strictest_base_configuration_is_strict(self) -> None:
        for extends in ('"@tsconfig/strictest/tsconfig.json"', '["@tsconfig/node22", "@tsconfig/strictest"]'):
            with self.subTest(extends=extends):
                files = {"jsconfig.json": f'{{"extends": {extends}}}', **ci("npx tsc -p jsconfig.json")}
                self.assertIn("strict mode bonus: tsc (jsconfig.json)", self._npm(files).message)

    def test_a_local_base_configuration_that_is_strict_makes_tsc_strict(self) -> None:
        base = {"tsconfig.base.json": '{"compilerOptions": {"strict": true}}'}
        for config, extends, command in (
            ("tsconfig.json", "./tsconfig.base.json", "npx tsc --noEmit"),
            ("tsconfig.json", "./tsconfig.base", "npx tsc --noEmit"),
            ("app/tsconfig.json", "../tsconfig.base.json", "npx tsc -p app"),
            # SchemaStore's `tsc --project ./jsconfig.json` (upstream #273).
            ("tsconfig.json", "./tsconfig.base.json", "npx tsc --project ./tsconfig.json"),
        ):
            with self.subTest(config=config, extends=extends):
                files = {**base, config: f'{{"extends": "{extends}"}}', **ci(command)}
                self.assertIn("; strict mode bonus: tsc (", self._npm(files).message)

    def test_without_strict_mode_it_is_suggested(self) -> None:
        files = {"tsconfig.json": '{"extends": "./base.json"}', **ci("npx vue-tsc --noEmit")}
        self.assertEqual(self._npm(files), Result.passed("tsc (tsconfig.json) runs", STRICT_HINT))
        self.assertEqual(self._npm(ci("npm ci")), Result.failed("no type checker runs", TYPE_HINT))

    def test_deno_checks_strictly_unless_told_not_to(self) -> None:
        strict = "deno check runs; strict mode bonus: deno check"
        self.assertEqual(self._deno(ci("deno test")), Result.passed(strict))
        lax = {"deno.json": '{"compilerOptions": {"strict": false}}', **ci("deno check main.ts")}
        self.assertEqual(self._deno(lax).details, (STRICT_HINT,))


class DependencyTests(unittest.TestCase):
    def _npm(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, "npm JavaScript", selected, files)

    def test_declared_dependencies_must_be_locked_even_in_a_library(self) -> None:
        declared = _package(main="index.js", peerDependencies={"react": "^19"})
        expected = Result.warned(
            "dependencies are declared in package.json (npm packages) but not locked",
            JS_PACKAGE_MANAGER.lock_hint,
            cause="core-only",
        )
        self.assertEqual(self._npm(dependency_management, declared), expected)
        locked = self._npm(dependency_management, {**declared, "pnpm-lock.yaml": "lockfileVersion: '9.0'\n"})
        self.assertEqual(
            locked,
            Result.passed("dependencies are declared in package.json (npm packages) and locked in pnpm-lock.yaml"),
        )

    def test_deno_imports_are_dependencies(self) -> None:
        files = {"deno.jsonc": '{"imports": {"@std/assert": "jsr:@std/assert@1"}}', "deno.lock": "{}"}
        expected = Result.passed("dependencies are declared in deno.jsonc (npm packages) and locked in deno.lock")
        self.assertEqual(run_in_layout(self, "Deno TypeScript", dependency_management, files), expected)

    def test_without_dependencies_there_is_nothing_to_lock(self) -> None:
        self.assertEqual(self._npm(dependency_management, {}), Result.passed("no dependencies are declared"))
        # Whether a package.json that does not parse declares any is unknown.
        broken = {"package.json": '{"main": "index.js", "dependencies": {', "index.js": ""}
        self.assertEqual(self._npm(dependency_management, broken).status, Status.UNKNOWN)

    def test_the_package_license_must_match_the_license_file(self) -> None:
        mit = "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        files = {"LICENSE": mit, **_package(main="index.js", license="Apache-2.0")}
        result = self._npm(license_, files)
        self.assertEqual(result.status, Status.WARN)
        self.assertIn("package.json declares Apache-2.0", result.details[0])
        self.assertEqual(self._npm(license_, {**files, **_package(license="MIT", main="a.js")}).status, Status.PASS)


class OutputTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, JAVASCRIPT_ECOSYSTEM)

    def test_node_modules_must_be_ignored(self) -> None:
        for entry in ("node_modules", "/node_modules/", "**/node_modules"):
            with self.subTest(entry=entry):
                self.assertEqual(self._run(vcs_ignore, {".gitignore": f"{entry}\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "dist/\n"}).status, Status.WARN)

    def test_dependencies_coverage_and_build_info_are_outputs_but_dist_is_not(self) -> None:
        result = self._run(committed_artifacts, {"coverage/lcov.info": "", "tsconfig.tsbuildinfo": ""})
        self.assertEqual(result.message, "2 build outputs are committed")
        self.assertEqual(self._run(committed_artifacts, {"dist/index.js": ""}).status, Status.PASS)
        # Only git, not a walk of the files, sees a committed node_modules.
        self.assertEqual(NODE_MODULES.artifact("packages/a/node_modules/x/index.js"), "packages/a/node_modules/")

    def test_the_platform_matrix_counts_node_deno_and_bun_versions(self) -> None:
        files = {
            GITHUB_WORKFLOW: """\
                jobs:
                  node:
                    runs-on: ${{ matrix.os }}
                    strategy:
                      matrix:
                        os: [ubuntu-latest, windows-latest]
                        node: ["22", lts/*]
                    steps:
                      - uses: actions/setup-node@v5
                        with:
                          node-version: ${{ matrix.node }}
                  deno:
                    runs-on: macos-latest
                    container: denoland/deno:alpine-2.5.0
                    steps:
                      - run: deno test
                """
        }
        result = self._run(platform_matrix, files)
        self.assertIn("3 runtime versions (2.5.0, 22, lts/*)", result.message)

    def test_an_actions_self_test_runs_the_node_its_definition_names(self) -> None:
        """An action's self-test (`uses: ./`) runs the Node its action.yml's `runs.using` names (upstream #227)."""
        files = {
            "action.yml": "name: Checkout\nruns:\n  using: 'node24'\n  main: dist/index.js\n",
            GITHUB_WORKFLOW: """\
                jobs:
                  test:
                    runs-on: ${{ matrix.os }}
                    strategy:
                      matrix:
                        os: [ubuntu-latest, macos-latest, windows-latest]
                    steps:
                      - uses: actions/checkout@v5
                      - uses: ./
                """,
        }
        result = self._run(platform_matrix, files)
        self.assertIn("3 OSes (linux, macos, windows), 1 runtime version (24)", result.message)
        # A long composite action is read in linear time, not by trying every way to split its lines.
        steps = "".join(f"    - run: echo {number}\n      shell: bash\n" for number in range(40))
        long_composite = f"using: composite\n  steps:\n{steps}"
        for composite in ("using: composite\n", "using: docker\n  image: Dockerfile\n", long_composite):
            with self.subTest(composite=composite):
                other = self._run(platform_matrix, {**files, "action.yml": f"name: x\nruns:\n  {composite}"})
                self.assertNotIn("(24)", other.message)


DENO_TASKS = '{\n  // tasks\n  "tasks": {"fmt": "deno fmt --check", "check": {"command": "deno check main.ts"}}\n}\n'
PACKAGES = {
    "package.json": json.dumps(
        {"scripts": {"pretest": "tsc --noEmit", "test": "vitest run", "posttest": "c8 report", "lint": "eslint ."}}
    ),
    "web/package.json": json.dumps({"scripts": {"build": "vite build"}}),
    "deno.jsonc": DENO_TASKS,
}


class ScriptExpansionTests(unittest.TestCase):
    """The package.json scripts and deno.json tasks a CI command runs are commands of the job too."""

    def _expanded(self, *steps: str) -> list[tuple[str, ...]]:
        with temp_project({**PACKAGES, **github_job("ubuntu-latest", *steps)}) as root:
            facts = make_context(root).facts
        return [command.argv for command in facts.of(Command) if command.via]

    def test_npm_runs_a_script_between_its_pre_and_post_scripts(self) -> None:
        expected = [("tsc", "--noEmit"), ("vitest", "run"), ("c8", "report")]
        for step in ("npm test", "npm t", "npm run test", "yarn test"):
            with self.subTest(step=step):
                self.assertEqual(self._expanded(step), expected)

    def test_a_tool_s_run_keeps_the_commands_that_led_to_it(self) -> None:
        with temp_project({**PACKAGES, **github_job("ubuntu-latest", "npm run lint")}) as root:
            facts = make_context(root).facts
        [step] = (command.origin for command in facts.of(Command) if not command.via)
        self.assertEqual({run.via for run in facts.of(ToolRun) if run.job != LOCAL}, {(step,)})

    def test_a_script_s_commands_are_at_its_place_in_the_package_under_its_own_shell(self) -> None:
        """A script runs with `sh -c` and no `-e`, whatever the step's shell: a command another follows cannot fail
        it."""
        scripts = {"prelint": "echo pre", "lint": "eslint . ; echo done"}
        files = {"package.json": json.dumps({"scripts": scripts}), **github_job("ubuntu-latest", "npm run lint")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        ran = {
            command.argv: (command.origin.path, command.origin.at, command.advisory)
            for command in facts.of(Command)
            if command.via
        }
        self.assertEqual(
            ran,
            {
                ("echo", "pre"): ("package.json", ("scripts", "prelint"), ""),
                ("eslint", "."): ("package.json", ("scripts", "lint"), "followed by other commands without set -e"),
                ("echo", "done"): ("package.json", ("scripts", "lint"), ""),
            },
        )

    def test_npm_stops_at_a_script_command_that_names_no_script(self) -> None:
        """`npm test` with no `test` script ends with "Missing script": nothing runs, where yarn runs a binary."""
        files = {"package.json": json.dumps({"scripts": {"lint": "eslint ."}})}
        ran = {}
        for step in ("npm test", "npm start", "npm run test", "yarn test"):
            with temp_project({**files, **github_job("ubuntu-latest", step)}) as root:
                facts = make_context(root).facts
            ran[step] = [command.argv for command in facts.of(Command) if command.via]
        self.assertEqual(ran, {"npm test": [], "npm start": [], "npm run test": [], "yarn test": [("test",)]})

    def test_workspace_scripts_are_those_of_the_folder_the_command_runs_in(self) -> None:
        files = {
            "package.json": json.dumps({"workspaces": ["tools"]}),
            "tools/package.json": json.dumps({"scripts": {"lint": "biome lint"}}),
            "web/package.json": json.dumps({"workspaces": ["packages/*"]}),
            "web/packages/a/package.json": json.dumps({"scripts": {"lint": "eslint ."}}),
        }
        with temp_project({**files, **github_job("ubuntu-latest", "cd web && npm run lint --workspaces")}) as root:
            facts = make_context(root).facts
        ran = [(command.argv, command.directory) for command in facts.of(Command) if command.via]
        self.assertEqual(ran, [(("eslint", "."), "web/packages/a")])

    def test_a_workspace_package_that_does_not_parse_does_not_hide_the_next(self) -> None:
        files = {
            "package.json": '{"workspaces": ["a", "b"]}',
            "a/package.json": "{",
            "b/package.json": json.dumps({"scripts": {"lint": "eslint ."}}),
        }
        with temp_project({**files, **github_job("ubuntu-latest", "npm run lint --workspaces")}) as root:
            facts = make_context(root).facts
        unknown = [(fact.subject, fact.origin.path) for fact in facts.of(Unknown) if fact.hides == "commands"]
        self.assertEqual(unknown, [("the script lint", "a/package.json")])
        self.assertEqual([command.argv for command in facts.of(Command) if command.via], [("eslint", ".")])

    def test_pnpm_and_bun_run_only_the_script(self) -> None:
        for step in ("pnpm test", "pnpm run test", "bun run test"):
            with self.subTest(step=step):
                self.assertEqual(self._expanded(step), [("vitest", "run")])

    def test_a_script_gets_the_arguments_its_package_manager_gives_it(self) -> None:
        """npm passes the positional words and what follows `--`, and takes the options before it as its own; yarn,
        pnpm and bun pass every word after the script's name (upstream #736)."""
        given = {
            "npm run lint -- --max-warnings 0": ("--max-warnings", "0"),
            "npm run lint src": ("src",),
            "npm run lint --silent": (),
            "npm run lint --prefix . src -- -c x.js": ("src", "-c", "x.js"),
            "npm --prefix . run lint -- --quiet": ("--quiet",),
            "npm run lint -- 'a b' --": ("a b", "--"),
            "yarn lint --fix": ("--fix",),
            "yarn run lint --fix src": ("--fix", "src"),
            "yarn --silent lint src": ("src",),
            "pnpm run lint --quiet": ("--quiet",),
            "pnpm lint -- --quiet": ("--", "--quiet"),
            "bun run lint --quiet": ("--quiet",),
        }
        for step, arguments in given.items():
            with self.subTest(step=step):
                self.assertEqual(self._expanded(step), [("eslint", ".", *arguments)])

    def test_pre_and_post_scripts_get_no_arguments(self) -> None:
        expected = [("tsc", "--noEmit"), ("vitest", "run", "--coverage"), ("c8", "report")]
        for step in ("npm test -- --coverage", "npm t -- --coverage", "yarn test --coverage"):
            with self.subTest(step=step):
                self.assertEqual(self._expanded(step), expected)

    def test_the_arguments_end_the_scripts_text(self) -> None:
        # So they reach the last command of a script that runs several.
        files = {"package.json": json.dumps({"scripts": {"check": "tsc --noEmit && eslint ."}})}
        with temp_project({**files, **github_job("ubuntu-latest", "npm run check -- --quiet")}) as root:
            facts = make_context(root).facts
        ran = [command.argv for command in facts.of(Command) if command.via]
        self.assertEqual(ran, [("tsc", "--noEmit"), ("eslint", ".", "--quiet")])

    def test_workspace_scripts_get_the_arguments_too(self) -> None:
        files = {
            "package.json": json.dumps({"workspaces": ["web"]}),
            "web/package.json": json.dumps({"scripts": {"lint": "eslint ."}}),
        }
        with temp_project({**files, **github_job("ubuntu-latest", "npm run lint --workspaces -- --quiet")}) as root:
            facts = make_context(root).facts
        self.assertEqual([command.argv for command in facts.of(Command) if command.via], [("eslint", ".", "--quiet")])

    def test_a_package_manager_pointed_at_a_directory_reads_its_package(self) -> None:
        self.assertEqual(self._expanded("npm --prefix web run build", "pnpm -C web build"), [("vite", "build")] * 2)
        # Its script runs there.
        with temp_project({**PACKAGES, **github_job("ubuntu-latest", "npm --prefix web run build")}) as root:
            facts = make_context(root).facts
        self.assertEqual([command.directory for command in facts.of(Command) if command.via], ["web"])

    def test_deno_tasks(self) -> None:
        self.assertEqual(
            self._expanded("deno task fmt", "deno task check"),
            [("deno", "fmt", "--check"), ("deno", "check", "main.ts")],
        )

    def test_package_manager_commands_are_not_scripts(self) -> None:
        commands = (
            "npm --version",
            "npm ci",
            "npm run",
            "pnpm install",
            "yarn add left-pad",
            "bun test",
        )
        self.assertEqual(self._expanded(*commands), [])
        # A name that is no script runs the binary of that name (upstream #188).
        self.assertEqual(self._expanded("pnpm vitest"), [("vitest",)])

    def test_a_script_that_does_not_exist_runs_nothing_where_the_manager_stops(self) -> None:
        """npm and pnpm stop with "Missing script", as every manager does without a package.json; yarn may run a
        binary of that name, so it is unknown."""
        steps = ("npm run build", "pnpm run build", "yarn run build", "npm --prefix gone run test", "deno task nope")
        with temp_project({**PACKAGES, **github_job("ubuntu-latest", *steps)}) as root:
            facts = make_context(root).facts
        self.assertEqual(
            [(fact.subject, fact.reason) for fact in facts.of(Unknown)],
            [("the script build", "package.json has none"), ("the task nope", "no deno.json defines it")],
        )
        self.assertFalse([command for command in facts.of(Command) if command.via])

    def test_a_script_or_task_in_a_file_that_does_not_parse_is_unknown(self) -> None:
        broken = {"package.json": '{"workspaces": ["web"]}', "web/package.json": "{", "deno.json": "{"}
        steps = ("npm --prefix web test", "npm run lint --workspaces", "deno task fmt")
        with temp_project({**broken, **github_job("ubuntu-latest", *steps)}) as root:
            facts = make_context(root).facts
        unknown = [(fact.subject, fact.origin.path) for fact in facts.of(Unknown) if fact.hides == "commands"]
        expected = [("the script test", "web/package.json"), ("the script lint", "web/package.json")]
        self.assertEqual(unknown, [*expected, ("the task fmt", "deno.json")])

    def test_vite_plus_runs_vitest_oxlint_and_oxfmt(self) -> None:
        # `vp test --run` (upstream #486); `vp check` checks formatting and lints the paths it is given.
        self.assertEqual(
            self._expanded("vp test --run", "vp lint src", "vp fmt --check", "vp check", "vp check --fix assets"),
            [
                ("vitest", "--run"),
                ("oxlint", "src"),
                ("oxfmt", "--check"),
                ("oxfmt", "--check"),
                ("oxlint",),
                ("oxfmt", "assets"),
                ("oxlint", "--fix", "assets"),
            ],
        )

    def test_pnpm_runs_every_script_a_regular_expression_matches(self) -> None:
        """`pnpm run "/^test:.*/"` runs every matching script, in workspace packages too (upstream #478).

        A pattern that matches none, or does not compile, is unknown; npm takes it for a name, and stops without it."""
        scripts = {"test": 'pnpm run "/^test:.*/"', "test:lint": "eslint .", "test:spec": "vitest run", "spec": "x"}
        files = {
            "package.json": json.dumps({"scripts": scripts}),
            "pnpm-workspace.yaml": "packages: [web]\n",
            "web/package.json": json.dumps({"scripts": {"build:esm": "vite build", "build:cjs": "rollup -c"}}),
        }
        steps = ("pnpm test", "pnpm -r run '/^build:/'", "pnpm run '/^lint/'", "pnpm run '/[/'", "npm run '/^test:/'")
        with temp_project({**files, **github_job("ubuntu-latest", *steps)}) as root:
            facts = make_context(root).facts
        ran = [command.argv for command in facts.of(Command) if command.via]
        expected = [
            ("pnpm", "run", "/^test:.*/"),
            ("eslint", "."),
            ("vitest", "run"),
            ("vite", "build"),
            ("rollup", "-c"),
        ]
        self.assertEqual(ran, expected)
        self.assertEqual(
            [(fact.subject, fact.reason) for fact in facts.of(Unknown)],
            [
                ("the script /^lint/", "package.json has none"),
                ("the script /[/", "/[/ is not a regular expression: unterminated character set at position 0"),
            ],
        )

    def test_bun_runs_a_file_that_is_no_script(self) -> None:
        # `bun run benchmark.ts` runs the file, unless a script has that name (upstream #486).
        steps = ("bun run benchmark.ts", "bun bench/run.mjs", "bun run test")
        with temp_project({**PACKAGES, **github_job("ubuntu-latest", *steps)}) as root:
            facts = make_context(root).facts
        self.assertEqual(facts.of(Unknown), ())
        self.assertEqual([command.argv for command in facts.of(Command) if command.via], [("vitest", "run")])


class TypecheckPatternsTests(unittest.TestCase):
    """The test files vitest type checks: its configuration's `typecheck.include`, from the configuration's folder,
    else the default from where it runs (#858)."""

    def test_the_include_of_the_configuration_it_reads_or_the_default(self) -> None:
        def include(path: str, *globs: str) -> Setting:
            return Setting(origin=Origin(path=path), tool="vitest typecheck", key="include", value=globs)

        facts = Facts([include("web/vitest.config.ts", "src/{a,b}.test-d.ts"), include("other/vitest.config.ts", "x")])
        run = one_command("vitest --typecheck")
        found = _typecheck_patterns(run, facts, "web/vitest.config.ts")
        self.assertEqual(found, ["web/src/a.test-d.ts", "web/src/b.test-d.ts"])
        self.assertEqual(_typecheck_patterns(run, facts, "web/none.config.ts")[0], "web/**/*.test-d.ts")
        self.assertEqual(_typecheck_patterns(run, facts, None)[0], "**/*.test-d.ts")
        self.assertEqual(_typecheck_patterns(replace(run, directory="app"), facts, None)[0], "app/**/*.test-d.ts")
        unset = Facts(
            [Setting(origin=Origin(path="vitest.config.ts"), tool="vitest typecheck", key="include", value="x")]
        )
        self.assertEqual(_typecheck_patterns(run, unset, "vitest.config.ts")[0], "**/*.test-d.ts")
