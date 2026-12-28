"""Settings that check nothing (upstream #477):

- jscpd with no threshold or other gate cannot fail CI;
- SwiftLint disabling every default rule checks nothing unless rules are enabled again;
- `dotnet_analyzer_diagnostic.severity = none` cancels AnalysisMode and leaves EnforceCodeStyleInBuild checking
  nothing; a category's line cancels only that category."""

from __future__ import annotations

import json
import unittest

from project_validator import policy_tables
from project_validator.checks.copy_paste_detection import copy_paste_detection
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Status
from tests.support import (
    GITHUB_WORKFLOW,
    checked_with_steps,
    checks_named,
    dotnet_projects,
    github_steps,
    make_context,
    said,
    temp_project,
)

JS = {"package.json": '{"name": "shop"}', "lib/shop.js": "module.exports = 1\n"}


def _super_linter(**env: str) -> dict[str, str]:
    step = {"uses": "super-linter/super-linter@v7", "env": {"VALIDATE_JSCPD": "true", **env}}
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [step]}}})}


_NO_GATE = "jscpd runs in CI but cannot fail it (it has no threshold, so it exits 0 whatever it finds)"


class JscpdWithoutThresholdTests(unittest.TestCase):
    def _result(self, line: str, **files: str) -> tuple[Status, str]:
        result = checked_with_steps(copy_paste_detection, {**JS, **files}, line)
        return result.status, said(result)

    def test_jscpd_with_no_threshold_cannot_fail(self) -> None:
        for line, files in (
            ("npx jscpd .", {}),
            ("npx --yes jscpd@4.3.0 src", {}),
            ("npx jscpd .", {".jscpd.json": '{"reporters": ["console"]}'}),
            ("npx jscpd --exitCode 0 .", {}),
        ):
            with self.subTest(line=line, files=files):
                status, text = self._result(line, **files)
                self.assertEqual(status, Status.FAIL, text)
                self.assertIn(_NO_GATE, text)

    def test_a_threshold_or_an_exit_code_makes_it_a_gate(self) -> None:
        for line, files in (
            ("npx jscpd . --threshold 5", {}),
            ("npx jscpd -t 0 .", {}),
            ("npx jscpd --threshold $LIMIT .", {}),
            ("npx jscpd --exitCode 1 .", {}),
            ("npx jscpd --exit-code 2 .", {}),
            ("npx jscpd src --baseline .jscpd-baseline.json --fail-on-new-clones", {}),
            ("npx jscpd .", {".jscpd.json": '{"threshold": 0}'}),
            ("npx jscpd .", {".jscpd.json": '{"exitCode": 1}'}),
            ("npx jscpd --config ci/cpd.json .", {"ci/cpd.json": '{"threshold": 3}'}),
            ("npx jscpd .", {"package.json": '{"name": "shop", "jscpd": {"threshold": 4}}'}),
        ):
            with self.subTest(line=line, files=files):
                self.assertEqual(self._result(line, **files)[0], Status.PASS)

    def test_a_command_that_only_prints_its_name_is_no_run_of_it(self) -> None:
        result = checked_with_steps(copy_paste_detection, JS, "echo jscpd --threshold 5", "npx jscpd .")
        self.assertIn(_NO_GATE, said(result))

    def test_a_threshold_on_its_command_line_no_share_passes_cannot_fail(self) -> None:
        status, text = self._result("npx jscpd --threshold 100 .")
        self.assertEqual(status, Status.FAIL, text)
        self.assertIn("jscpd runs in CI but cannot fail it (its options let everything through: --threshold 100)", text)

    def test_a_configuration_the_project_does_not_hold_is_no_advisory_run(self) -> None:
        """jscpd fails on a `--config` file it can't read."""
        self.assertEqual(self._result("npx jscpd --config missing.json .")[0], Status.PASS)

    def test_super_linter_runs_jscpd_with_the_project_s_configuration_or_its_own(self) -> None:
        """super-linter's default jscpd config sets `threshold: 0`; `.github/linters/.jscpd.json` replaces it."""
        workflow = _super_linter()
        self.assertEqual(self._result_of(workflow)[0], Status.PASS)
        status, text = self._result_of({**workflow, ".github/linters/.jscpd.json": '{"reporters": ["console"]}'})
        self.assertEqual(status, Status.FAIL, text)
        self.assertIn(_NO_GATE, text)
        self.assertEqual(
            self._result_of({**workflow, ".github/linters/.jscpd.json": '{"threshold": 2}'})[0], Status.PASS
        )
        renamed = _super_linter(LINTER_RULES_PATH="lint", JSCPD_CONFIG_FILE="cpd.json")
        self.assertEqual(self._result_of({**renamed, "lint/cpd.json": "{}"})[0], Status.FAIL)

    def _result_of(self, files: dict[str, str]) -> tuple[Status, str]:
        with temp_project({**JS, **files}) as root:
            result = copy_paste_detection.run(make_context(root))
        return result.status, said(result)

    def test_jscpd_in_a_script_ci_runs_is_judged_by_the_script_s_command_line(self) -> None:
        """jscpd is claimed by its command, not by a script's name (`scripts/run-jscpd.sh`)."""
        workflow = github_steps("run: bash scripts/run-jscpd.sh")
        gated = {**workflow, "scripts/run-jscpd.sh": "npx jscpd --threshold 0 .\n"}
        self.assertEqual(self._result_of(gated)[0], Status.PASS)
        status, text = self._result_of({**workflow, "scripts/run-jscpd.sh": "npx jscpd .\n"})
        self.assertEqual(status, Status.FAIL, text)
        self.assertIn(_NO_GATE, text)
        self.assertEqual(self._result_of({**workflow, "scripts/run-jscpd.sh": "echo done\n"})[0], Status.FAIL)


SWIFT = {"Package.swift": "// swift-tools-version:5.9\nimport PackageDescription\n", "Sources/SnapKit/View.swift": ""}
_DEFAULTS = tuple(policy_tables.load("swiftlint_rules")["default_rules"])


def _swiftlint(disabled: tuple[str, ...], more: str = "") -> dict[str, str]:
    listed = "".join(f"  - {rule}\n" for rule in disabled)
    return {**SWIFT, ".swiftlint.yml": f"disabled_rules:\n{listed}{more}"}


class SwiftLintEveryDefaultRuleDisabledTests(unittest.TestCase):
    def test_disabling_every_default_rule_leaves_it_nothing_to_check(self) -> None:
        result = checked_with_steps(static_analysis, _swiftlint(_DEFAULTS), "swiftlint --strict")
        self.assertNotEqual(result.status, Status.PASS, result)
        self.assertIn("CI runs SwiftLint, but its settings leave it nothing to check", said(result), result)
        self.assertIn(".swiftlint.yml disabled_rules", said(result), result)

    def test_a_default_rule_left_on_or_a_rule_enabled_again_is_checked(self) -> None:
        for files in (
            _swiftlint(_DEFAULTS[1:]),
            _swiftlint(_DEFAULTS, "opt_in_rules:\n  - force_unwrapping\n"),
            _swiftlint(_DEFAULTS, "only_rules:\n  - force_cast\n"),
            _swiftlint(_DEFAULTS, "custom_rules:\n  no_print:\n    regex: 'print\\('\n"),
        ):
            with self.subTest(files=files[".swiftlint.yml"][-60:]):
                self.assertEqual(checked_with_steps(static_analysis, files, "swiftlint --strict").status, Status.PASS)

    def test_an_empty_list_of_rules_enabled_again_enables_none(self) -> None:
        files = _swiftlint(_DEFAULTS, "opt_in_rules: []\n")
        self.assertNotEqual(checked_with_steps(static_analysis, files, "swiftlint --strict").status, Status.PASS)


_WARNINGS = (
    "<AnalysisMode>All</AnalysisMode><EnforceCodeStyleInBuild>true</EnforceCodeStyleInBuild><Nullable>enable</Nullable>"
)
_SECURITY = "<AnalysisModeSecurity>All</AnalysisModeSecurity>"
_BLANKET = "dotnet_analyzer_diagnostic.severity = none\n"


def _editorconfig(path: str, text: str, props: str = _WARNINGS) -> dict[str, str]:
    return {**dotnet_projects(props, other=""), path: f"root = true\n\n{text}"}


class EditorconfigTurningAnalyzersOffTests(unittest.TestCase):
    """`<AnalysisMode>All</AnalysisMode>` beside an .editorconfig setting every analyzer severity to none (#481)."""

    def _check(self, name: str, files: dict[str, str]) -> tuple[Status, str]:
        result = checked_with_steps(checks_named(name)[0], files, "dotnet build")
        return result.status, said(result)

    def test_every_diagnostic_off_leaves_analysis_mode_in_place_but_not_enforced(self) -> None:
        for section in ("[*]", "[*.cs]", "[*.{cs,vb}]", "[**.cs]", "[**/*.cs]"):
            with self.subTest(section=section):
                status, text = self._check(
                    "compiler-warnings", _editorconfig(".editorconfig", f"{section}\n{_BLANKET}")
                )
                self.assertEqual(status, Status.WARN, text)
                self.assertIn("AnalysisMode Recommended or All runs in CI but cannot fail it", text)
                self.assertIn(".editorconfig sets dotnet_analyzer_diagnostic.severity = none", text)

    def test_the_code_style_rules_off_leave_enforce_code_style_in_build_checking_nothing(self) -> None:
        """EnforceCodeStyleInBuild is code-formatting (#870): the blanket severity line, the Style category's (its
        rules, IDE0055's formatting among them) or `RunAnalyzers` false leave it nothing to check; another category's
        line does not."""
        off = "EnforceCodeStyleInBuild runs in CI but checks nothing (its settings turn the code-style rules off: "
        found = [
            self._check("code-formatting", files)
            for files in (
                _editorconfig(".editorconfig", f"[*.cs]\n{_BLANKET}"),
                _editorconfig(".editorconfig", "[*.cs]\ndotnet_analyzer_diagnostic.category-Style.severity = none\n"),
                _editorconfig(".editorconfig", "[*.cs]\n", f"{_WARNINGS}<RunAnalyzers>false</RunAnalyzers>"),
            )
        ]
        self.assertEqual([status for status, _ in found], [Status.FAIL] * 3)
        self.assertEqual([off in text for _, text in found], [True] * 3)
        self.assertIn(".editorconfig dotnet_analyzer_diagnostic.category-Style.severity = none", found[1][1])
        self.assertIn("Directory.Build.props RunAnalyzers = false", found[2][1])
        other = "[*.cs]\ndotnet_analyzer_diagnostic.category-Performance.severity = none\n"
        errors = f"{_WARNINGS}<TreatWarningsAsErrors>true</TreatWarningsAsErrors>"
        self.assertEqual(self._check("code-formatting", _editorconfig(".editorconfig", other, errors))[0], Status.PASS)

    def test_only_an_editorconfig_in_scope_for_the_c_sharp_files_cancels_it(self) -> None:
        for path, text in (
            ("src/Logging/.editorconfig", f"[*.cs]\n{_BLANKET}"),
            (".editorconfig", f"[*.md]\n{_BLANKET}"),
            (".editorconfig", f"[tests/**.cs]\n{_BLANKET}"),
            (".editorconfig", _BLANKET),
            (".editorconfig", "[*.cs]\ndotnet_analyzer_diagnostic.severity = warning\n"),
        ):
            with self.subTest(path=path, text=text):
                self.assertEqual(self._check("compiler-warnings", _editorconfig(path, text))[0], Status.PASS)
        global_config = {**dotnet_projects(_WARNINGS, other=""), ".globalconfig": f"is_global = true\n{_BLANKET}"}
        self.assertEqual(self._check("compiler-warnings", global_config)[0], Status.WARN)

    def test_a_category_turned_off_cancels_only_what_that_category_is(self) -> None:
        security_off = "[*.cs]\ndotnet_analyzer_diagnostic.category-Security.severity = none\n"
        status, text = self._check("security-scanning", _editorconfig(".editorconfig", security_off, _SECURITY))
        self.assertIn(".NET security analyzers, but its settings leave it nothing to check", text)
        self.assertEqual(self._check("security-scanning", dotnet_projects(_SECURITY, other=""))[1].count("nothing"), 0)
        style_off = "[*.cs]\ndotnet_analyzer_diagnostic.category-Style.severity = none\n"
        status, text = self._check("compiler-warnings", _editorconfig(".editorconfig", style_off))
        self.assertEqual(status, Status.PASS, text)
        self.assertIn(
            "AnalysisMode Recommended or All: .editorconfig turns the Style category off "
            "(dotnet_analyzer_diagnostic.category-Style.severity = none)",
            text,
        )


if __name__ == "__main__":
    unittest.main()
