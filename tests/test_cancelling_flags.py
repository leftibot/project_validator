"""A later flag that undoes an earlier one wins (upstream #477); the pairs are in policy/inert_commands.toml.

`cargo clippy -- -D warnings -A warnings` leaves warnings-as-errors in place but not enforced, naming both flags: FAIL
where the core is undone, WARN where only the rest is.
"""

from __future__ import annotations

import unittest

from project_validator.core import Result, Status
from tests.support import checked_with_steps, checks_named, dotnet_projects, said

RUST = {"Cargo.toml": "[package]\nname = 'rhai'\nversion = '0.1.0'\n", "src/lib.rs": "pub fn rhai() {}\n"}
DART = {
    "pubspec.yaml": "name: flutter_expandable_table\n",
    "lib/table.dart": "class Table {}\n",
    "analysis_options.yaml": "include: package:lints/recommended.yaml\n",
}


def _result(name: str, files: dict[str, str], line: str) -> Result:
    return checked_with_steps(checks_named(name)[0], files, line)


# (check, the project, the step whose later flag undoes an earlier one, the same without it, the flags named, status)
UNDONE = (
    (
        "warnings-as-errors",
        RUST,
        "cargo clippy -- -D warnings -A warnings",
        "cargo clippy -- -D warnings",
        ("-A warnings", "-D warnings"),
        Status.FAIL,
    ),
    (
        "compiler-warnings",
        RUST,
        "cargo clippy --all-targets -- -D warnings -W clippy::pedantic -A clippy::pedantic",
        "cargo clippy --all-targets -- -D warnings -W clippy::pedantic",
        ("-A clippy::pedantic", "-W clippy::pedantic"),
        Status.WARN,
    ),
    (
        "warnings-as-errors",
        DART,
        "dart analyze --fatal-infos --no-fatal-infos",
        "dart analyze --fatal-infos",
        ("--no-fatal-infos", "--fatal-infos"),
        Status.FAIL,
    ),
)


class LaterFlagWinsTests(unittest.TestCase):
    def test_a_flag_a_later_one_undoes_is_in_place_but_not_enforced(self) -> None:
        for name, files, line, _, flags, status in UNDONE:
            with self.subTest(line=line):
                result = _result(name, files, line)
                self.assertEqual(result.status, status, result)
                self.assertIn("cannot fail it", said(result), result)
                for flag in flags:
                    self.assertIn(flag, said(result), result)

    def test_the_same_flag_left_as_it_is_is_enforced(self) -> None:
        for name, files, _, kept, _, _ in UNDONE:
            with self.subTest(line=kept):
                self.assertEqual(_result(name, files, kept).status, Status.PASS)

    def test_the_last_flag_is_the_one_the_tool_reads(self) -> None:
        """`--no-fatal-infos --fatal-infos` makes infos fatal."""
        result = _result("warnings-as-errors", DART, "flutter analyze --no-fatal-infos --fatal-infos")
        self.assertEqual(result.status, Status.PASS, result)
        result = _result("warnings-as-errors", RUST, "cargo clippy -- -A warnings -D warnings")
        self.assertEqual(result.status, Status.PASS, result)

    def test_flags_for_different_lints_do_not_undo_each_other(self) -> None:
        result = _result("warnings-as-errors", RUST, "cargo clippy -- -D warnings -A clippy::too_many_lines")
        self.assertEqual(result.status, Status.PASS, result)


_ROSLYNATOR = '<PackageReference Include="Roslynator.Analyzers" Version="4.12.0" />'


def _dotnet(props: str = "", project: str = "", other: str | None = None) -> dict[str, str]:
    props = f"<TreatWarningsAsErrors>true</TreatWarningsAsErrors>{props}"
    return dotnet_projects(props, project, other, references=_ROSLYNATOR)


class AnalyzersTurnedOffTests(unittest.TestCase):
    """`RunAnalyzers` or `EnableNETAnalyzers` false, or `AnalysisMode` None, turn every .NET analyzer off."""

    def test_a_build_whose_settings_turn_every_analyzer_off_runs_none(self) -> None:
        for setting in (
            "<RunAnalyzers>false</RunAnalyzers>",
            "<EnableNETAnalyzers>false</EnableNETAnalyzers>",
            "<AnalysisMode>None</AnalysisMode>",
        ):
            with self.subTest(setting=setting):
                result = _result(
                    "static-analysis", _dotnet(f"<AnalysisLevel>latest-all</AnalysisLevel>{setting}"), "dotnet build"
                )
                self.assertNotEqual(result.status, Status.PASS, result)
                self.assertIn("CI runs Roslynator, but its settings leave it nothing to check", said(result), result)
                self.assertIn(setting.split(">")[0].lstrip("<"), said(result), result)

    def test_the_security_analyzers_turned_off_scan_nothing(self) -> None:
        props = "<AnalysisModeSecurity>Recommended</AnalysisModeSecurity><RunAnalyzers>false</RunAnalyzers>"
        result = _result("security-scanning", _dotnet(props), "dotnet build")
        self.assertIn(".NET security analyzers runs in CI but checks nothing", said(result), result)

    def test_analyzers_on_in_some_project_still_run(self) -> None:
        self.assertEqual(_result("static-analysis", _dotnet(), "dotnet build").status, Status.PASS)
        files = _dotnet(project="<RunAnalyzers>false</RunAnalyzers>", other="")
        self.assertEqual(_result("static-analysis", files, "dotnet build").status, Status.PASS)
        files = _dotnet(project="<RunAnalyzers>false</RunAnalyzers>", other="<RunAnalyzers>false</RunAnalyzers>")
        self.assertNotEqual(_result("static-analysis", files, "dotnet build").status, Status.PASS)

    def test_every_shared_msbuild_file_turns_the_projects_below_off(self) -> None:
        """#910: MSBuild reads Directory.Build.targets above every project, as it reads Directory.Build.props."""
        for name in ("Directory.Build.targets", "Directory.Packages.props"):
            with self.subTest(name=name):
                files = {
                    **_dotnet(other=""),
                    name: "<Project><PropertyGroup><RunAnalyzers>false</RunAnalyzers></PropertyGroup></Project>",
                }
                result = _result("static-analysis", files, "dotnet build")
                self.assertIn("its settings leave it nothing to check", said(result), result)
                self.assertIn(f"every analyzer off: {name} RunAnalyzers = false)", said(result), result)

    def test_a_nowarn_list_stays_per_rule(self) -> None:
        props = "<NoWarn>$(NoWarn);CA1000;CA1001;CA1002</NoWarn>"
        self.assertEqual(_result("static-analysis", _dotnet(props), "dotnet build").status, Status.PASS)


if __name__ == "__main__":
    unittest.main()
