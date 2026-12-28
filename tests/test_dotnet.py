"""The .NET profile's rules, judged by the generic checks in the MSBuild project layouts."""

from __future__ import annotations

import unittest
from typing import ClassVar

from project_validator.core import Result, Status
from project_validator.ecosystems.dotnet import BUILD_OUTPUT, DOTNET, NUGET_PACKAGES, projects_reached
from project_validator.facts import Facts, Origin
from project_validator.facts.build import BuildTarget
from project_validator.facts.scopes import Reached
from project_validator.facts.tools import ToolRun
from project_validator.questions.practices import warning_answers
from tests.support import (
    GITHUB_WORKFLOW,
    checked_with_steps,
    checks_named,
    ci,
    dotnet_projects,
    github_job,
    make_context,
    project_facts,
    run_as,
    run_in_layout,
    temp_project,
)
from tests.support import command as ci_command

(
    CODE_FORMATTING,
    COMPILER_WARNINGS,
    COVERAGE,
    DEPENDENCY_AUDIT,
    DEPENDENCY_MANAGEMENT,
    FUNCTION_LIMITS,
    LICENSE,
    PLATFORM_MATRIX,
    SECURITY_SCANNING,
    STATIC_ANALYSIS,
    TESTS_RUN,
    WARNINGS_AS_ERRORS,
) = checks_named(
    "code-formatting",
    "compiler-warnings",
    "coverage",
    "dependency-audit",
    "dependency-management",
    "function-limits",
    "license",
    "platform-matrix",
    "security-scanning",
    "static-analysis",
    "tests-run",
    "warnings-as-errors",
)
BUILD = "dotnet build -c Release"
CSHARP = "MSBuild C#"
FSHARP = "MSBuild F#"


def _props(*properties: str, items: str = "") -> dict[str, str]:
    group = "".join(f"<{name}>{value}</{name}>" for name, value in (p.split("=", 1) for p in properties))
    return {"Directory.Build.props": f"<Project><PropertyGroup>{group}</PropertyGroup>{items}</Project>\n"}


TEST_PROJECT = {
    "tests/App.Tests/App.Tests.csproj": '<PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.14.1" />',
    "tests/App.Tests/AddTests.cs": "public class AddTests { [Fact] public void Adds() { assert true; } }\n",
}
CAKE_SCRIPT = """\
var target = Argument("target", "Build");
Task("Build")
    .Does(() => DotNetBuild(SOLUTION_FILE));
Task("Test")
    .IsDependentOn("Build")
    .Does(() =>
    {
        DotNetTest(SOLUTION_FILE, new DotNetTestSettings { NoBuild = true });
    });
Task("TestAll")
    .IsDependentOn("Test");
Task("Package")
    .IsDependentOn("Build");
Task("Ci").IsDependentOn("Package").IsDependentOn("TestAll");
RunTarget(target);
"""
REFERENCE = '<ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13.0.3" /></ItemGroup>'
PACKAGES = _props(items=REFERENCE)


class EveryCsharpFileTests(unittest.TestCase):
    def test_a_section_matches_every_csharp_file_or_one_folder_s(self) -> None:
        from project_validator.ecosystems.dotnet.tools import _every_csharp_file

        for section, every in (("*.cs", True), ("**/*.cs", True), ("**.cs", True), ("*.{cs,vb}", True)):
            with self.subTest(section=section):
                self.assertEqual(_every_csharp_file(section), every)
        for section in ("tests/**.cs", "src/*.cs", "p*.cs", "*.vb"):
            with self.subTest(section=section):
                self.assertFalse(_every_csharp_file(section))


class RecognitionTests(unittest.TestCase):
    def test_bin_and_obj_beside_a_project_are_build_output(self) -> None:
        files = {"App.csproj": "", "obj/Generated.cs": "", "tools/bin/Run.fs": ""}
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual(structure.languages, frozenset({"F#"}))

    def test_project_and_solution_files_are_build_files_that_name_no_language(self) -> None:
        with temp_project({"App.slnx": "", "global.json": "{}", "Directory.Build.props": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.build_systems), (frozenset(), frozenset({"MSBuild"})))


class BuildSettingTests(unittest.TestCase):
    def test_analyzers_count_in_the_msbuild_settings_or_on_the_command_line(self) -> None:
        props = _props("AnalysisLevel=latest-recommended", "Nullable=enable")
        result = run_in_layout(self, CSHARP, COMPILER_WARNINGS, {**props, **ci(BUILD)})
        self.assertEqual(result.status, Status.PASS)
        # The defaults are the core: without a CI build, no setting makes up for them (#870).
        alone = run_in_layout(self, CSHARP, COMPILER_WARNINGS, props)
        self.assertEqual(alone.message, "the core of the C# warning settings is missing: C#'s default warnings")
        partial = run_in_layout(self, CSHARP, COMPILER_WARNINGS, ci(f"{BUILD} -p:Nullable=enable"))
        self.assertEqual(partial.message, "missing C# warning settings: AnalysisMode Recommended or All")

    def test_fsharp_turns_on_compiler_warnings(self) -> None:
        props = _props("WarnOn=3390;1182")
        self.assertEqual(run_in_layout(self, FSHARP, COMPILER_WARNINGS, {**props, **ci(BUILD)}).status, Status.PASS)
        # A build keeps the defaults, the core; <WarnOn> is the rest (#870).
        self.assertEqual(run_in_layout(self, FSHARP, COMPILER_WARNINGS, ci(BUILD)).status, Status.WARN)
        self.assertEqual(run_in_layout(self, FSHARP, COMPILER_WARNINGS, props).status, Status.FAIL)

    def test_warnings_as_errors_in_a_project_or_on_the_command_line(self) -> None:
        for files in ({**_props("TreatWarningsAsErrors=true"), **ci("dotnet test")}, ci(f"{BUILD} -warnaserror")):
            with self.subTest(files=files):
                self.assertEqual(run_as(self, WARNINGS_AS_ERRORS, files, DOTNET).status, Status.PASS)
        # Making only some warnings errors is not treating warnings as errors.
        only_some = ci(f"{BUILD} -warnaserror:CS8602")
        self.assertEqual(run_as(self, WARNINGS_AS_ERRORS, only_some, DOTNET).status, Status.FAIL)

    def test_a_project_s_settings_reach_that_project_and_shared_ones_every_project_below(self) -> None:
        """A unit is covered when every project compiling its C# gets the setting (docs/rules.md section 4), which
        reaches the projects MSBuild applies it to (docs/reading.md)."""
        errors = "<Project><PropertyGroup><TreatWarningsAsErrors>true</TreatWarningsAsErrors></PropertyGroup></Project>"
        one = {"src/App/App.csproj": errors, **TEST_PROJECT, **ci(BUILD)}
        result = run_in_layout(self, CSHARP, WARNINGS_AS_ERRORS, one)
        # The test project is a unit of its own, auxiliary: its FAIL is a FAIL at half weight (#934).
        self.assertEqual(result.status, Status.FAIL)
        reached = (
            "tests/App.Tests (tests only): TreatWarningsAsErrors is found but reaches none of the C# files in "
            "tests/App.Tests"
        )
        self.assertIn(reached, result.details)
        shared = {**_props("TreatWarningsAsErrors=true"), **TEST_PROJECT, **ci(BUILD)}
        self.assertEqual(run_in_layout(self, CSHARP, WARNINGS_AS_ERRORS, shared).status, Status.PASS)

    def test_formatters_check_without_changing(self) -> None:
        # dotnet format and CSharpier format C#; Fantomas formats F#.
        for layout, command in (
            (CSHARP, "dotnet format --verify-no-changes"),
            (CSHARP, "dotnet csharpier check ."),
            (CSHARP, "csharpier --check ."),
            (FSHARP, "dotnet fantomas --check ."),
        ):
            with self.subTest(command=command):
                self.assertEqual(run_in_layout(self, layout, CODE_FORMATTING, ci(command)).status, Status.PASS)
                other = FSHARP if layout == CSHARP else CSHARP
                self.assertEqual(run_in_layout(self, other, CODE_FORMATTING, ci(command)).status, Status.FAIL)
        rewritten = run_in_layout(self, CSHARP, CODE_FORMATTING, ci("dotnet format"))
        self.assertEqual(rewritten.status, Status.FAIL)
        self.assertIn("only to rewrite files", rewritten.message)


_COVERLET_RUN = "dotnet test /p:CollectCoverage=true"
_CONSOLE = "coverlet tests/bin/App.Tests.dll --target dotnet"
# coverlet runs with thresholds (#921): files, and the coverage check's status.
COVERLET_THRESHOLDS = {
    "all types by default": (ci(f"{_COVERLET_RUN} /p:Threshold=80"), Status.PASS),
    "line only": (ci("dotnet test -p:CollectCoverage=true -p:Threshold=80 -p:ThresholdType=line"), Status.WARN),
    "one per type": (
        ci(f'{_COVERLET_RUN} /p:Threshold=\\"80%2c0\\" /p:ThresholdType=\\"line%2cbranch\\"'),
        Status.WARN,
    ),
    "in one -p": (ci("dotnet test '/p:CollectCoverage=true;Threshold=80;ThresholdType=branch'"), Status.PASS),
    "in the project": (
        {**_props("CollectCoverage=true", "Threshold=80", "ThresholdType=method"), **ci("dotnet test")},
        Status.WARN,
    ),
    "the command over the project": (
        {**_props("CollectCoverage=true", "ThresholdType=line"), **ci("dotnet test -p:Threshold=80")},
        Status.WARN,
    ),
    # Two values for the three default types: lines and branches.
    "fewer values than types": (ci(f'{_COVERLET_RUN} /p:Threshold=\\"80%2c70\\"'), Status.PASS),
    # A setting of another tool's is not MSBuild's.
    "not MSBuild's": (
        {**_props("CollectCoverage=true"), ".ocamlformat": "Threshold = 80\n", **ci("dotnet test")},
        Status.FAIL,
    ),
    "console": (ci(f"{_CONSOLE} --threshold 80 --threshold-type branch"), Status.PASS),
    "console, at 0": (ci(f"{_CONSOLE} --threshold 0"), Status.FAIL),
    "collector": (ci('dotnet test --collect "XPlat Code Coverage" /p:Threshold=80'), Status.FAIL),
    # A threshold that is no number is not known (#812).
    "not a number": (ci(f"{_COVERLET_RUN} /p:Threshold=$MIN"), Status.UNKNOWN),
    "not a number, in the project": (
        {**_props("CollectCoverage=true", "Threshold=$(MIN)"), **ci("dotnet test")},
        Status.UNKNOWN,
    ),
    "console, not a number": (ci(f"{_CONSOLE} --threshold $MIN"), Status.UNKNOWN),
}


class TestAndCoverageTests(unittest.TestCase):
    def test_tests_need_a_test_project(self) -> None:
        files = {**TEST_PROJECT, **ci("dotnet test")}
        self.assertEqual(
            run_in_layout(self, CSHARP, TESTS_RUN, files),
            Result.passed(
                "src/App: [Fact], [Test] or [TestMethod] methods in a test project "
                "(one referencing the test SDK or a test framework): 1 file in tests/App.Tests, run by dotnet test; "
                "tests/App.Tests (tests only): [Fact], [Test] or [TestMethod] methods in a test project "
                "(one referencing the test SDK or a test framework): 1 file, run by dotnet test"
            ),
        )
        no_sdk = {"tests/AddTests.cs": "[Fact] void Adds() { assert true; }"}
        self.assertIn("no tests found", run_in_layout(self, CSHARP, TESTS_RUN, no_sdk).message)
        no_tests = {"tests/App.Tests/App.Tests.csproj": '<Project Sdk="MSTest.Sdk/3.9.3" />'}
        self.assertIn("no tests found", run_in_layout(self, CSHARP, TESTS_RUN, no_tests).message)

    def test_a_cake_target_runs_the_tests_its_tasks_run(self) -> None:
        """A Cake target whose tasks call `DotNetTest` runs tests (upstream #482); other targets run none."""
        cake = {"build.cake": CAKE_SCRIPT, **TEST_PROJECT}
        for line in (
            "dotnet tool run dotnet-cake --target=Test --configuration=Release",
            "dotnet cake --target TestAll",
            "dotnet cake build.cake -t Test",
            "dotnet-cake --target=Ci",
        ):
            with self.subTest(line=line):
                self.assertEqual(run_in_layout(self, CSHARP, TESTS_RUN, {**cake, **ci(line)}).status, Status.PASS)
        for line in ("dotnet cake --target=Package", "dotnet cake"):
            with self.subTest(line=line):
                self.assertEqual(run_in_layout(self, CSHARP, TESTS_RUN, {**cake, **ci(line)}).status, Status.FAIL)

    def test_fsharp_tests_have_attributes_too(self) -> None:
        files = {"App.Tests.fsproj": '<Project Sdk="MSTest.Sdk" />', "Tests.fs": "[<Fact>]\nlet adds () = ()\n"}
        self.assertEqual(run_in_layout(self, FSHARP, TESTS_RUN, {**files, **ci("dotnet test")}).status, Status.PASS)

    def test_coverage_is_coverlet_or_microsofts_tools(self) -> None:
        settings = {"coverage.runsettings": '<DataCollector friendlyName="XPlat code coverage" />'}
        for files in (
            ci('dotnet test --collect "XPlat Code Coverage"'),
            ci("dotnet test /p:CollectCoverage=true"),
            ci("dotnet-coverage collect dotnet test"),
            ci("dotnet test --coverage --coverage-output-format cobertura"),
            {**settings, **ci("dotnet test --settings coverage.runsettings")},
            {
                **settings,
                **_props("RunSettingsFilePath=./coverage.runsettings"),
                **ci("dotnet test"),
            },
            {**_props("CollectCoverage=true"), **ci("dotnet test")},
            ci("coverlet tests/bin/App.Tests.dll --target dotnet"),
        ):
            with self.subTest(files=files):  # measured, though no threshold enforces it
                result = run_as(self, COVERAGE, files, DOTNET)
                self.assertEqual(result.status, Status.FAIL)
                self.assertRegex(
                    result.message, "^branch coverage is (measured|reported) with .*, but no threshold fails CI"
                )
        # Settings count when CI runs the tests that read them.
        for files in (settings, {**settings, **ci("dotnet test")}, _props("CollectCoverage=true")):
            with self.subTest(files=files):
                result = run_as(self, COVERAGE, files, DOTNET)
                self.assertEqual(result.message, "no branch coverage measurement found in what CI runs")

    def test_coverlet_s_threshold_gates_its_types(self) -> None:
        """coverlet.msbuild's Threshold and the console tool's --threshold (#921) gate line, branch and method coverage
        by default, or the ThresholdType given; the collector takes no threshold."""
        for case, (files, status) in COVERLET_THRESHOLDS.items():
            with self.subTest(case=case):
                self.assertEqual(run_as(self, COVERAGE, files, DOTNET).status, status)
        both = ci("coverlet App.Tests.dll --threshold 0 --threshold-type line --threshold-type branch")
        note = "coverlet's threshold fails no run (line: 0, branch: 0): in place but not enforced"
        self.assertEqual(run_as(self, COVERAGE, both, DOTNET).details[-1], note)

    def test_coverlet_s_threshold_in_every_msbuild_spelling_gates(self) -> None:
        """`--property:` sets a property as `-p:` does, and MSBuild's escapes (`%2C`) ignore case (#921)."""
        for line in (
            "dotnet test --property:CollectCoverage=true --property:Threshold=80",
            'dotnet test /p:CollectCoverage=true /p:Threshold=\\"80%2C70\\" /p:ThresholdType=\\"line%2Cbranch\\"',
        ):
            with self.subTest(line=line):
                self.assertEqual(run_as(self, COVERAGE, ci(line), DOTNET).status, Status.PASS)

    def test_coverlet_reads_the_project_s_threshold(self) -> None:
        """Each coverlet run measures lines and branches, and reads the project's threshold properties it uses."""
        cases = {
            "console": (ci(f"{_CONSOLE} --threshold 0"), (), "line: 0, method: 0, branch: 0"),
            "command line": (
                {**_props("ThresholdType=line"), **ci(f"{_COVERLET_RUN} -p:Threshold=0")},
                ("Directory.Build.props",),
                "line: 0",
            ),
            "project": (
                {**_props("CollectCoverage=true", "Threshold=0"), **ci("dotnet test -p:ThresholdType=branch")},
                ("Directory.Build.props",),
                "branch: 0",
            ),
        }
        for case, (files, read, ungated) in cases.items():
            with self.subTest(case=case), temp_project({**TEST_PROJECT, **files}) as root:
                [run] = [run for run in make_context(root).facts.of(ToolRun) if run.tool == "coverlet"]
                self.assertEqual(
                    (run.read, {"line", "branch"} <= run.provides["coverage"], run.ungated), (read, True, ungated)
                )


class SecurityAndAnalysisTests(unittest.TestCase):
    def test_nuget_audit_of_every_package_or_a_vulnerable_listing(self) -> None:
        for files in (
            {**_props("NuGetAuditMode=all", items=REFERENCE), **ci("dotnet restore")},
            {**PACKAGES, **ci("dotnet list package --vulnerable --include-transitive")},
            {**PACKAGES, **ci("dotnet package list --vulnerable")},
        ):
            with self.subTest(files=files):
                self.assertEqual(run_as(self, DEPENDENCY_AUDIT, files, DOTNET).status, Status.PASS)
        direct_only = {**_props("NuGetAuditMode=direct", items=REFERENCE), **ci("dotnet restore")}
        self.assertEqual(run_as(self, DEPENDENCY_AUDIT, direct_only, DOTNET).status, Status.FAIL)

    def test_security_analyzers_or_security_code_scan(self) -> None:
        editorconfig = {".editorconfig": "[*.cs]\ndotnet_analyzer_diagnostic.category-Security.severity = error\n"}
        package = _props(items='<ItemGroup><PackageReference Include="SecurityCodeScan.VS2019" /></ItemGroup>')
        mode = _props("AnalysisModeSecurity=Recommended")
        for files in (editorconfig, package, mode):
            with self.subTest(files=files):
                built = {**files, **ci(BUILD)}
                self.assertEqual(run_in_layout(self, CSHARP, SECURITY_SCANNING, built).status, Status.PASS)
                # The analyzers run when CI builds the project.
                self.assertEqual(run_in_layout(self, CSHARP, SECURITY_SCANNING, files).status, Status.FAIL)

    def test_an_analyzer_package_is_static_analysis(self) -> None:
        package = _props(
            "TreatWarningsAsErrors=true",
            items='<ItemGroup><PackageReference Include="StyleCop.Analyzers" /></ItemGroup>',
        )
        result = run_in_layout(self, CSHARP, STATIC_ANALYSIS, {**package, **ci(BUILD)})
        self.assertEqual(result, Result.passed("StyleCop.Analyzers (Directory.Build.props) runs"))
        # Analyzer packages analyse C#; FSharpLint analyses F#.
        self.assertEqual(run_in_layout(self, FSHARP, STATIC_ANALYSIS, {**package, **ci(BUILD)}).status, Status.FAIL)
        fsharplint = ci("dotnet fsharplint lint App.fsproj")
        self.assertEqual(run_in_layout(self, FSHARP, STATIC_ANALYSIS, fsharplint).status, Status.PASS)
        self.assertEqual(
            run_in_layout(self, CSHARP, STATIC_ANALYSIS, {**package, **ci("dotnet restore")}).status, Status.FAIL
        )

    def test_an_analyzer_package_counts_only_where_the_build_fails_on_it(self) -> None:
        """Its rules report at their .editorconfig severity: a build fails on them only with warnings as errors, or
        with them, or every diagnostic, at error (#964)."""
        package = '<ItemGroup><PackageReference Include="Roslynator.Analyzers" /></ItemGroup>'
        editorconfig = "root = true\n[*.cs]\n{}\n"
        for props, line, config, status in (
            ((), BUILD, None, Status.FAIL),
            ((), f"{BUILD} -warnaserror", None, Status.PASS),
            ((), f"{BUILD} -p:TreatWarningsAsErrors=true", None, Status.PASS),
            (("TreatWarningsAsErrors=true",), BUILD, None, Status.PASS),
            # Its own rules as errors, by property or on the command line; others' leave it warning.
            (("WarningsAsErrors=$(WarningsAsErrors);RCS1001",), BUILD, None, Status.PASS),
            (("WarningsAsErrors=CA2000",), BUILD, None, Status.FAIL),
            ((), f"{BUILD} -warnaserror:RCS1001", None, Status.PASS),
            ((), f"{BUILD} '-p:WarningsAsErrors=CA2000;RCS1001'", None, Status.PASS),
            ((), f"{BUILD} /warnaserror:CS0168", None, Status.FAIL),
            ((), BUILD, "dotnet_diagnostic.RCS1001.severity = error", Status.PASS),
            ((), BUILD, "dotnet_analyzer_diagnostic.severity = error", Status.PASS),
            ((), BUILD, "dotnet_diagnostic.SA1000.severity = error", Status.FAIL),
            ((), BUILD, "dotnet_diagnostic.RCS1001.severity = warning", Status.FAIL),
            ((), BUILD, "dotnet_analyzer_diagnostic.category-Style.severity = error", Status.FAIL),
        ):
            files = {**_props(*props, items=package), **ci(line)}
            if config:
                files[".editorconfig"] = editorconfig.format(config)
            with self.subTest(props=props, line=line, config=config):
                result = run_in_layout(self, CSHARP, STATIC_ANALYSIS, files)
                self.assertEqual(result.status, status, result)
        warns = run_in_layout(self, CSHARP, STATIC_ANALYSIS, {**_props(items=package), **ci(BUILD)})
        self.assertIn("its findings stay warnings", " ".join((warns.message, *warns.details)))

    def test_function_length_is_measured_by_lizard_except_for_fsharp(self) -> None:
        self.assertEqual(run_in_layout(self, CSHARP, FUNCTION_LIMITS, {}).status, Status.FAIL)
        skipped = run_in_layout(self, FSHARP, FUNCTION_LIMITS, {})
        # No known tool limits the length of F# functions.
        self.assertEqual(skipped.status, Status.SKIP)


class DependencyTests(unittest.TestCase):
    def test_package_references_are_locked_by_lock_files(self) -> None:
        expected = Result.warned(
            "dependencies are declared in Directory.Build.props (NuGet) but not locked",
            NUGET_PACKAGES.lock_hint,
            cause="core-only",
        )
        self.assertEqual(run_as(self, DEPENDENCY_MANAGEMENT, PACKAGES, DOTNET), expected)
        locked = run_as(self, DEPENDENCY_MANAGEMENT, {**PACKAGES, "packages.lock.json": "{}"}, DOTNET)
        self.assertEqual(
            locked.message,
            "dependencies are declared in Directory.Build.props (NuGet) and locked in packages.lock.json",
        )

    def test_the_package_license_expression_is_the_declared_license(self) -> None:
        mit = "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        files = {"LICENSE": mit, **_props("PackageLicenseExpression=Apache-2.0")}
        result = run_in_layout(self, CSHARP, LICENSE, files)
        self.assertIn("Directory.Build.props declares Apache-2.0", result.details[0])

    def test_object_directories_and_assemblies_are_outputs(self) -> None:
        self.assertEqual(BUILD_OUTPUT.artifact("src/App/obj/project.assets.json"), "src/App/obj/")
        self.assertEqual(BUILD_OUTPUT.artifact("lib/Newtonsoft.Json.dll"), "lib/Newtonsoft.Json.dll")
        self.assertIsNone(BUILD_OUTPUT.artifact("bin/release.sh"))

    def test_the_platform_matrix_counts_sdk_versions(self) -> None:
        files = {
            GITHUB_WORKFLOW: """\
                jobs:
                  linux:
                    runs-on: ubuntu-latest
                    container: mcr.microsoft.com/dotnet/sdk:10.0
                    steps:
                      - run: dotnet test
                  windows:
                    runs-on: windows-latest
                    steps:
                      - uses: actions/setup-dotnet@v4
                        with:
                          dotnet-version: 9.0.x
                """
        }
        self.assertIn("2 .NET SDK versions (10.0, 9.0.x)", run_as(self, PLATFORM_MATRIX, files, DOTNET).message)


class ProjectsReachedTests(unittest.TestCase):
    def test_shared_settings_reach_the_projects_below_and_a_project_s_its_own(self) -> None:
        targets = Facts(
            BuildTarget(origin=Origin(path=path), build_system=build, name=path, directory=path.rpartition("/")[0])
            for path, build in (
                ("src/a/a.csproj", "MSBuild"),
                ("src/b.csproj", "MSBuild"),
                ("tools/t.csproj", "MSBuild"),
                ("src/c", "CMake"),
            )
        )
        below = Reached("MSBuild", frozenset({"src/a/a.csproj", "src/b.csproj"}))
        self.assertEqual(projects_reached("src/Directory.Build.props", targets), below)
        self.assertEqual(projects_reached("src/b.csproj", targets), Reached("MSBuild", frozenset({"src/b.csproj"})))


_FULL = "<AnalysisMode>All</AnalysisMode><Nullable>enable</Nullable>"
_FSPROJ = (
    '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework>{more}</PropertyGroup>'
    '<ItemGroup><Compile Include="Lib.fs" /></ItemGroup></Project>'
)


def _with_fsharp(props: str, more: str = "") -> dict[str, str]:
    """A C# project and an F# one, `props` in the Directory.Build.props above both."""
    return {
        **dotnet_projects(props),
        "src/Lib/Lib.fsproj": _FSPROJ.format(more=more),
        "src/Lib/Lib.fs": "module Lib\nlet x = 1\n",
    }


def _found(language: str, files: dict[str, str], line: str = "dotnet build") -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The settings found for `language`'s compiler-warnings, with where, in a project built by `line` in CI."""
    with temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
        [answer] = warning_answers(language, make_context(root).facts).units
    return answer.compiled[0].found


class WarningLevelTests(unittest.TestCase):
    """C# and F# warn by default: the core is a CI build keeping the defaults, `<WarningLevel>` not lowered (#870)."""

    def _run(self, files: dict[str, str], line: str = "dotnet build") -> Result:
        return checked_with_steps(COMPILER_WARNINGS, files, line)

    def test_a_build_keeping_the_defaults_is_the_core(self) -> None:
        self.assertEqual(
            self._run(dotnet_projects()),
            Result.warned(
                "missing C# warning settings: AnalysisMode Recommended or All, Nullable enable",
                "found C#'s default warnings",
                "enable AnalysisMode Recommended or All, Nullable enable",
                cause="core-only",
            ),
        )
        self.assertEqual(self._run(dotnet_projects(_FULL)).status, Status.PASS)

    def test_each_project_built_keeps_its_defaults(self) -> None:
        found = _found("C#", dotnet_projects(other=""))
        self.assertEqual(found[0], ("C#'s default warnings", ("src/Logging/Logging.csproj", "src/Web/Web.csproj")))

    def test_without_a_build_compiling_in_ci_there_is_no_core(self) -> None:
        lines = ("echo build", "dotnet test --no-build", "dotnet restore")
        found = [self._run(dotnet_projects(_FULL), line) for line in lines]
        failed = "the core of the C# warning settings is missing: C#'s default warnings"
        self.assertEqual([result.message for result in found], [failed] * 3)
        compiling = ("dotnet test", "dotnet pack", "dotnet publish", "dotnet msbuild", "msbuild App.sln")
        self.assertEqual([self._run(dotnet_projects(_FULL), line).status for line in compiling], [Status.PASS] * 5)

    def test_a_warning_level_below_the_default_lowers_them_naming_where(self) -> None:
        lowered = self._run(dotnet_projects(f"{_FULL}<WarningLevel>3</WarningLevel>"))
        hint = (
            "build in CI without a <WarningLevel> below 4, and set <AnalysisMode>All</AnalysisMode> and "
            "<Nullable>enable</Nullable> in Directory.Build.props"
        )
        self.assertEqual(
            (lowered.status, lowered.causes, lowered.details[-1]),
            (Status.FAIL, ("no-core",), "C#'s default warnings: lowered in Directory.Build.props"),
        )
        # Nothing found: the hint names the level and the rest.
        self.assertEqual(self._run(dotnet_projects(), "echo hi").details[-1], hint)
        on_the_line = self._run(dotnet_projects(_FULL), "dotnet build -p:WarningLevel=0")
        self.assertEqual(on_the_line.message, "the core of the C# warning settings is missing: C#'s default warnings")

    def test_only_a_level_below_the_default_is_named_as_lowering(self) -> None:
        """Without a CI build the core is missing; a level at the default is not where."""
        found = [
            self._run(dotnet_projects(f"{_FULL}<WarningLevel>{level}</WarningLevel>"), "echo hi").details[-1]
            for level in ("3", "4")
        ]
        self.assertEqual(found[0], "C#'s default warnings: lowered in Directory.Build.props")
        self.assertNotIn("missing in", found[1])

    def test_the_default_level_or_above_keeps_them(self) -> None:
        levels = ("4", "5", "9999")
        found = [self._run(dotnet_projects(f"{_FULL}<WarningLevel>{level}</WarningLevel>")).status for level in levels]
        found += [self._run(dotnet_projects(_FULL), "dotnet build -p:WarningLevel=4").status]
        self.assertEqual(found, [Status.PASS] * 4)

    def test_a_level_the_reader_does_not_resolve_is_unknown(self) -> None:
        """It could be 0: unknown, naming it (docs/rules.md section 1), not kept."""
        why = "WarningLevel is {}, which the reader does not resolve: it may lower the default warnings"
        in_props = self._run(dotnet_projects(f"{_FULL}<WarningLevel>$(Level)</WarningLevel>"))
        on_the_line = self._run(dotnet_projects(_FULL), "dotnet build -p:WarningLevel=$LEVEL")
        self.assertEqual(
            (in_props.status, in_props.details[0].partition(" (")[0]),
            (Status.UNKNOWN, f"not read: the warning level in Directory.Build.props: {why.format('$(Level)')}"),
        )
        self.assertEqual(
            (on_the_line.status, on_the_line.details[0].partition(" (")[0]),
            (Status.UNKNOWN, f"not read: the warning level on a CI build's command line: {why.format('$LEVEL')}"),
        )
        # It hides nothing another check asks.
        others = ("tests-run", "coverage", "static-analysis", "code-formatting", "warnings-as-errors")
        unresolved = dotnet_projects("<WarningLevel>$(Level)</WarningLevel>")
        found = [checked_with_steps(check, unresolved, "dotnet build").status for check in checks_named(*others)]
        self.assertEqual(found, [Status.FAIL] * 5)
        # A command that builds nothing gives no level, and compiles nothing: the core is missing.
        restored = self._run(dotnet_projects(_FULL), "dotnet restore -p:WarningLevel=$LEVEL")
        self.assertEqual(restored.status, Status.FAIL)

    def test_each_language_has_its_own_default_level(self) -> None:
        """fsc's default is 3, csc's 4: level 3 lowers C#'s alone."""
        files = _with_fsharp("<WarningLevel>3</WarningLevel>")
        self.assertEqual(_found("C#", files)[:1], ())
        self.assertEqual(_found("F#", files)[0], ("F#'s default warnings", ("src/Lib/Lib.fsproj",)))
        self.assertEqual(_found("F#", _with_fsharp("<WarningLevel>2</WarningLevel>"))[:1], ())
        self.assertEqual(_found("F#", _with_fsharp(""), "dotnet build -p:WarningLevel=2")[:1], ())

    def test_a_project_lowering_its_own_leaves_the_others_theirs(self) -> None:
        files = _with_fsharp("", more="<WarningLevel>1</WarningLevel>")
        self.assertEqual(_found("F#", files)[:1], ())
        self.assertEqual(_found("C#", files)[0][0], "C#'s default warnings")

    def test_a_lowered_project_alone_is_missed(self) -> None:
        """The other project keeps its defaults: the reach names what is missed, not the whole build."""
        lowered = "<PropertyGroup><WarningLevel>3</WarningLevel></PropertyGroup>"
        result = self._run(dotnet_projects(_FULL, other=lowered))
        self.assertEqual((result.status, result.details[0]), (Status.FAIL, "src/Web/Program.cs"))
        self.assertEqual(_found("C#", dotnet_projects(other=lowered))[0][1], ("src/Logging/Logging.csproj",))

    def test_with_no_project_file_read_the_build_keeps_them_unless_a_setting_lowers_them(self) -> None:
        code = {"Logger.cs": "public class Logger {}\n"}
        props = "<Project><PropertyGroup><WarningLevel>3</WarningLevel></PropertyGroup></Project>"
        self.assertEqual(_found("C#", code)[0], ("C#'s default warnings", ("CI",)))
        self.assertEqual(_found("C#", {**code, "Directory.Build.props": props})[:1], ())

    def test_fsharp_s_hint_names_its_level_and_its_rest(self) -> None:
        result = run_in_layout(self, FSHARP, COMPILER_WARNINGS, {})
        self.assertEqual(
            result.details[-1],
            "build in CI without a <WarningLevel> below 3, and turn on F# warnings with <WarnOn> (or --warnon:)",
        )


class CodeStyleInBuildTests(unittest.TestCase):
    """EnforceCodeStyleInBuild is code-formatting: each build of the projects it reaches checks the .editorconfig
    style (docs/rules.md section 2, #870)."""

    # IDE0055, the formatting rule, at error: a build fails on it (#964).
    STYLE: ClassVar = {
        ".editorconfig": "root = true\n[*.cs]\nindent_style = space\ndotnet_diagnostic.IDE0055.severity = error\n"
    }
    ON = "<EnforceCodeStyleInBuild>true</EnforceCodeStyleInBuild>"

    def _run(self, files: dict[str, str], line: str = "dotnet build") -> Result:
        return checked_with_steps(CODE_FORMATTING, {**files, **self.STYLE}, line)

    def test_a_build_with_it_set_checks_the_formatting(self) -> None:
        found = [
            self._run(dotnet_projects(self.ON)),
            self._run(dotnet_projects("<EnforceCodeStyleInBuild> True </EnforceCodeStyleInBuild>")),
            self._run(dotnet_projects(), "dotnet build -p:EnforceCodeStyleInBuild=true"),
        ]
        passed = Result.passed(".editorconfig is defined and CI runs EnforceCodeStyleInBuild")
        self.assertEqual(found, [passed] * 3)

    def test_without_a_build_or_set_false_it_checks_nothing(self) -> None:
        found = [
            self._run(dotnet_projects(self.ON), "dotnet test --no-build").status,
            self._run(dotnet_projects("<EnforceCodeStyleInBuild>false</EnforceCodeStyleInBuild>")).status,
            self._run(dotnet_projects(), "dotnet build -p:EnforceCodeStyleInBuild=false").status,
        ]
        self.assertEqual(found, [Status.FAIL] * 3)

    def test_its_run_reads_the_setting_s_file(self) -> None:
        with temp_project(
            {**dotnet_projects(self.ON), **self.STYLE, **github_job("ubuntu-latest", "dotnet build")}
        ) as root:
            runs = [run for run in make_context(root).facts.of(ToolRun) if run.tool == "EnforceCodeStyleInBuild"]
        self.assertEqual([run.read for run in runs], [("Directory.Build.props",)])

    def test_it_reaches_the_projects_its_setting_reaches(self) -> None:
        files = dotnet_projects(project=f"<PropertyGroup>{self.ON}</PropertyGroup>", other="")
        result = self._run(files)
        self.assertEqual(
            (result.status, result.details[0]), (Status.FAIL, "no run reaches src/Web/ (1 lines, 50% of the C# lines)")
        )

    def test_it_counts_only_where_the_build_fails_on_the_style(self) -> None:
        """The style rules report at their .editorconfig severity: IDE0055, the Style category or every diagnostic at
        error, or warnings as errors for every project it reaches, make the build fail on them (#964)."""
        for config, props, status in (
            ("indent_style = space", self.ON, Status.FAIL),
            ("dotnet_diagnostic.IDE0055.severity = error", self.ON, Status.PASS),
            ("dotnet_analyzer_diagnostic.category-Style.severity = error", self.ON, Status.PASS),
            ("dotnet_analyzer_diagnostic.severity = error", self.ON, Status.PASS),
            ("dotnet_diagnostic.IDE0005.severity = error", self.ON, Status.FAIL),
            ("indent_style = space", f"{self.ON}<TreatWarningsAsErrors>true</TreatWarningsAsErrors>", Status.PASS),
        ):
            files = {**dotnet_projects(props), ".editorconfig": f"root = true\n[*.cs]\n{config}\n"}
            with self.subTest(config=config, props=props):
                result = checked_with_steps(CODE_FORMATTING, files, "dotnet build")
                self.assertEqual(result.status, status, result)
        # Warnings as errors in one project only leave the other's build warning.
        partial = dotnet_projects(
            self.ON,
            project="<PropertyGroup><TreatWarningsAsErrors>true</TreatWarningsAsErrors></PropertyGroup>",
            other="",
        )
        files = {**partial, ".editorconfig": "root = true\n[*.cs]\nindent_style = space\n"}
        self.assertNotEqual(checked_with_steps(CODE_FORMATTING, files, "dotnet build").status, Status.PASS)

    def test_the_hint_names_it_beside_the_formatters(self) -> None:
        hint = self._run(dotnet_projects()).details[-1]
        self.assertIn("dotnet build with <EnforceCodeStyleInBuild>true</EnforceCodeStyleInBuild>", hint)


class OnlyWarnsTests(unittest.TestCase):
    """Whether a build can fail on an analyzer's findings, by the projects its run reaches (#964)."""

    ERRORS = "<PropertyGroup><TreatWarningsAsErrors>true</TreatWarningsAsErrors></PropertyGroup>"
    PACKAGE = '<ItemGroup><PackageReference Include="Roslynator.Analyzers" /></ItemGroup>'
    STYLE = "<PropertyGroup><EnforceCodeStyleInBuild>true</EnforceCodeStyleInBuild></PropertyGroup>"
    WARNS = "its findings stay warnings: set its rules to error in .editorconfig, or treat warnings as errors"

    def test_warnings_as_errors_must_reach_every_project_the_run_reaches(self) -> None:
        from project_validator.ecosystems.dotnet import only_warns
        from project_validator.ecosystems.dotnet.tools import CODE_STYLE_IN_BUILD_NAME

        facts = project_facts(dotnet_projects(project=self.ERRORS, other=""))
        logging = projects_reached("src/Logging/Logging.csproj", facts)
        run = ci_command("dotnet build")
        # Reaching only Logging, it fails there; reaching the whole build (None), Web's warnings stay.
        for reached, said in ((logging, ""), (None, self.WARNS)):
            with self.subTest(reached=reached):
                self.assertEqual(only_warns(CODE_STYLE_IN_BUILD_NAME, run, facts, reached), said)
        # Only warnings as errors set true counts, not another warning setting or the property set false.
        for props in ("<Nullable>enable</Nullable>", "<TreatWarningsAsErrors>false</TreatWarningsAsErrors>"):
            with self.subTest(props=props):
                other = project_facts(dotnet_projects(props, other=""))
                self.assertEqual(only_warns(CODE_STYLE_IN_BUILD_NAME, run, other, None), self.WARNS)

    def test_an_analyzer_or_the_style_reaches_only_the_projects_that_turn_it_on(self) -> None:
        from project_validator.ecosystems.dotnet import _analyzer_package
        from project_validator.ecosystems.dotnet.tools import _checks_code_style

        for more, claim in ((self.PACKAGE, _analyzer_package("Roslynator")), (self.STYLE, _checks_code_style)):
            with self.subTest(more=more):
                facts = project_facts(dotnet_projects(project=self.ERRORS + more, other=""))
                run = claim(ci_command("dotnet build"), facts)
                self.assertEqual(
                    (run.advisory, tuple(run.read)) if run else None, ("", ("src/Logging/Logging.csproj",))
                )

    def test_an_analyzer_package_reaches_the_projects_that_reference_it_and_says_why_it_warns(self) -> None:
        from project_validator.ecosystems.dotnet import _analyzer_package

        files = {**dotnet_projects(other=""), "Directory.Build.props": f"<Project>{self.PACKAGE}</Project>"}
        facts = project_facts(files)
        run = _analyzer_package("Roslynator")(ci_command("dotnet build"), facts)
        reached = projects_reached("Directory.Build.props", facts)
        self.assertEqual(len(reached.targets), 2)
        self.assertEqual((run.advisory, run.reached) if run else None, (self.WARNS, reached))

    def test_an_editorconfig_severity_reaches_the_projects_below_its_folder(self) -> None:
        """`tests/.editorconfig` sets nothing for the projects in src/; `src/Logging/`'s only for Logging (#964)."""
        from project_validator.ecosystems.dotnet import only_warns

        config = "root = true\n[*.cs]\ndotnet_analyzer_diagnostic.severity = error\n"
        for where, said in (
            (".editorconfig", ""),
            ("src/.editorconfig", ""),
            ("tests/.editorconfig", self.WARNS),
            ("src/Logging/.editorconfig", self.WARNS),
        ):
            with self.subTest(where=where):
                facts = project_facts({**dotnet_projects(other=""), where: config})
                self.assertEqual(only_warns("Roslynator", ci_command("dotnet build"), facts, None), said)

    def test_only_msbuild_s_warnings_as_errors_names_a_rule_an_error(self) -> None:
        """`<NoWarn>RCS1001</NoWarn>` turns the rule off, not into an error; another tool's `WarningsAsErrors` key is
        not MSBuild's (#964)."""
        from project_validator.ecosystems.dotnet import only_warns
        from project_validator.facts import Facts, Origin, Setting

        files = dotnet_projects("<NoWarn>RCS1001</NoWarn>", references=self.PACKAGE)
        found = project_facts(files)
        other = Setting(
            origin=Origin(path="Directory.Build.props"), tool="other", key="WarningsAsErrors", value="RCS1001"
        )
        for facts in (found, Facts([*found.all, other])):
            with self.subTest(facts=len(facts.all)):
                self.assertEqual(only_warns("Roslynator", ci_command("dotnet build"), facts, None), self.WARNS)
