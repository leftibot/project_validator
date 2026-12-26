""".NET's tools: test runners, coverage, formatters, analyzers, scanners and auditors, and the settings they read."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from xml.etree import ElementTree

from project_validator.ecosystems.dotnet import (
    CSHARP,
    DOTNET_LANGUAGES,
    FSHARP,
    MSBUILD_PROPERTY_OPTION,
    SETTINGS_FILES,
    WARNING_LEVEL,
    WARNING_LEVEL_OPTION,
    analyzers_off,
    builds_project,
    category_off,
    code_style_off,
    msbuild_property,
    projects_reached,
    unresolved_level,
)
from project_validator.facts import Command, Facts, Setting, Unknown, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import option_values, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.coverage import Gates, Granularity, coverage_tool, gated_on, measured, reported
from project_validator.facts.expansion import joined
from project_validator.facts.formatting import FORMAT, Enforcement, flagged, format_tool
from project_validator.facts.paths import directory_of
from project_validator.facts.scopes import joined as joined_reach
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, file_reader, matched_settings, settings, xml_root
from project_validator.facts.suppressions import Marker
from project_validator.facts.testing import TestFile, TestFiles, test_runner, tested
from project_validator.facts.tools import Definition, Run, defined_by, provided, starts, unless_off
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.editorconfig import EDITORCONFIG
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

CSHARPIER_FILES = file_reader("CSharpier", (".csharpierrc", ".csharpierrc.json", ".csharpierrc.yaml"))


# Each has defaults: dotnet format and Fantomas read .editorconfig, CSharpier its own file.
DOTNET_FORMAT = format_tool(
    name="dotnet format",
    languages=frozenset({CSHARP}),
    can={Enforcement.CHECK: "dotnet format --verify-no-changes", Enforcement.APPLY: "dotnet format"},
    formats=flagged(("dotnet", "format"), checks=("--verify-no-changes",)),
    style=defined_by(files=(EDITORCONFIG.name,)),
)


CSHARPIER = format_tool(
    name="CSharpier",
    languages=frozenset({CSHARP}),
    can={Enforcement.CHECK: "csharpier check .", Enforcement.APPLY: "csharpier format ."},
    formats=flagged(("csharpier",), ("dotnet", "csharpier"), checks=("check", "--check")),
    style=defined_by(files=("CSharpier",)),
)


_CODE_STYLE_OPTION = re.compile(rf"{MSBUILD_PROPERTY_OPTION}EnforceCodeStyleInBuild=true\b", re.IGNORECASE)


def _checks_code_style(command: Command, facts: Facts) -> Run | None:
    """A build checking the .editorconfig code style, IDE0055's formatting among it, in the projects
    EnforceCodeStyleInBuild true reaches (docs/rules.md section 2: it is code-formatting; #870)."""
    if not builds_project(command):
        return None
    if any(_CODE_STYLE_OPTION.search(word) for word in resolved(command)):
        return provided(FORMAT, Enforcement.CHECK)
    read = [
        found
        for found in facts.settings("MSBuild")
        if found.key == "EnforceCodeStyleInBuild" and str(found.value).strip().lower() == "true"
    ]
    if not read:
        return None
    reached = joined_reach(projects_reached(found.path, facts) for found in read)
    return replace(provided(FORMAT, Enforcement.CHECK, read=read), reached=reached)


CODE_STYLE_IN_BUILD = format_tool(
    name="EnforceCodeStyleInBuild",
    languages=frozenset({CSHARP}),
    can={Enforcement.CHECK: "dotnet build with <EnforceCodeStyleInBuild>true</EnforceCodeStyleInBuild>"},
    formats=unless_off(_checks_code_style, code_style_off),
    style=defined_by(files=(EDITORCONFIG.name,)),
    reads=("MSBuild",),
)


FANTOMAS = format_tool(
    name="Fantomas",
    languages=frozenset({FSHARP}),
    can={Enforcement.CHECK: "fantomas --check .", Enforcement.APPLY: "fantomas ."},
    formats=flagged(("fantomas",), ("dotnet", "fantomas"), checks=("--check",)),
    style=defined_by(files=(EDITORCONFIG.name,)),
)


# xUnit, NUnit and MSTest, in C# ([Fact]) and F# ([<Fact>]).
DOTNET_TEST_FILES = TestFiles(
    name="[Fact], [Test] or [TestMethod] methods in a test project (one referencing the test SDK or a test framework)",
    languages=DOTNET_LANGUAGES,
    path=re.compile(r"\.(?:cs|fs)$"),
    contains=re.compile(r"\[<?\s*(?:Fact|Theory|Test|TestCase|TestMethod|DataTestMethod)\b"),
)


# Packages that make a test project: the test SDK, or a framework with its own runner (xunit.v3, TUnit).
_TEST_PACKAGES = re.compile(r"Microsoft\.NET\.Test\.Sdk|xunit(?:\.v3)?(?:\.[\w.-]+)?|NUnit|MSTest(?:\.\w+)*|TUnit")
# SDKs that make test projects without naming the test SDK (dotnet's Arcade).
_TEST_SDKS = re.compile(r"MSTest\.Sdk|Microsoft\.DotNet\.Arcade\.Sdk")


def _test_project(facts: Facts) -> bool:
    """Whether a project references the test SDK or a framework, or uses a test-making SDK."""
    settings_ = facts.settings("MSBuild")
    return any(
        (found.key == "PackageReference" and _TEST_PACKAGES.fullmatch(str(found.value)))
        or (found.key == "Sdk" and _TEST_SDKS.match(str(found.value)))
        for found in settings_
    )


def _dotnet_tests(facts: Facts) -> Iterator[str]:
    """The test files, when a test project runs them."""
    if _test_project(facts):
        yield from (test.origin.path for test in facts.of(TestFile) if test.kind == DOTNET_TEST_FILES.name)


DOTNET_TEST = test_runner(
    name="dotnet test",
    languages=DOTNET_LANGUAGES,
    how="dotnet test",
    runs=lambda command, _facts: tested() if resolved(command)[:2] == ("dotnet", "test") else None,
    tests=Definition(found=_dotnet_tests, default=False, describe=DOTNET_TEST_FILES.name, from_test_units=True),
    reads=("MSBuild",),
)


# coverlet and Microsoft's code coverage both measure branches.
_COLLECT_COVERAGE = re.compile(msbuild_property("CollectCoverage", "true"), re.IGNORECASE)


_ELEMENT = re.compile(r"<(\w+)>\s*([^<]*?)\s*</\1>")


_REFERENCE = re.compile(r"""<(?:Global)?PackageReference\s+(?:Include|Update)\s*=\s*["']([^"']+)""")


_FRIENDLY_NAME = re.compile(r"""friendlyName\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def _read_msbuild_files(path: str, text: str) -> Iterator[Setting | Unknown]:
    """An MSBuild file's settings; a warning level it does not resolve is also an unknown (#870)."""
    found = list(_read_msbuild_properties(path, text))
    yield from found
    for level in (setting for setting in found if isinstance(setting, Setting) and setting.key == WARNING_LEVEL):
        yield from unresolved_level(f"the warning level in {path}", level.value, level.origin)


def _given_levels(command: Command) -> Iterator[Unknown]:
    """A warning level a build's command line gives that the reader does not resolve (`-p:WarningLevel=$LEVEL`)."""
    if builds_project(command):
        for word in resolved(command):
            for found in WARNING_LEVEL_OPTION.finditer(word):
                yield from unresolved_level("the warning level on a CI build's command line", found[1], command.origin)


def _read_msbuild_properties(path: str, text: str) -> Iterator[Setting]:
    """An MSBuild file's properties, package references and SDKs; matched by regex if it does not parse."""
    root = xml_root("MSBuild", path, text)
    if isinstance(root, Unknown):
        found = ((match[1], match[2]) for match in _ELEMENT.finditer(text))
        yield from settings("MSBuild", path, found, heuristic=True)
        yield from matched_settings("MSBuild", path, text, {"PackageReference": (_REFERENCE, None)})
        return
    properties = ((child.tag, (child.text or "").strip()) for group in root.iter("PropertyGroup") for child in group)
    yield from settings("MSBuild", path, properties)
    references = (
        reference.get("Include") or reference.get("Update") or ""
        for kind in ("PackageReference", "GlobalPackageReference")
        for reference in root.iter(kind)
    )
    yield from settings("MSBuild", path, (("PackageReference", name) for name in references if name))
    yield from settings("MSBuild", path, (("Sdk", sdk) for sdk in _sdks(root)))


def _sdks(root: ElementTree.Element) -> dict[str, None]:
    """The project's SDK, and those it imports (`<Import Sdk=... />`, `<Sdk Name=... />`)."""
    imported = (element.get("Sdk") for element in root.iter("Import"))
    named = (element.get("Name") for element in root.iter("Sdk"))
    return dict.fromkeys(sdk for sdk in (root.get("Sdk"), *imported, *named) if sdk)


def _read_run_settings(path: str, text: str) -> Iterator[Setting]:
    """The data collectors a .runsettings file adds, by friendly name."""
    root = xml_root("VSTest", path, text)
    if isinstance(root, Unknown):
        yield from matched_settings("VSTest", path, text, {"DataCollector": (_FRIENDLY_NAME, None)})
        return
    names = (collector.get("friendlyName", "") for collector in root.iter("DataCollector"))
    yield from settings("VSTest", path, (("DataCollector", name) for name in names))


def _dotnet_test(command: Command) -> tuple[str, ...] | None:
    argv = resolved(command)
    return argv if starts_with(argv, ("dotnet", "test")) else None


def _named_run_settings(command: Command) -> list[str]:
    argv = _dotnet_test(command) or ()
    return [joined(command.directory, path) for path in option_values(argv, "--settings", "-s")]


MSBUILD_PROPERTIES = SettingsReader(
    name="MSBuild", files=SETTINGS_FILES, read=_read_msbuild_files, given_by=_given_levels
)


RUN_SETTINGS = SettingsReader(
    name="VSTest", files=("*.runsettings",), read=_read_run_settings, named_by=_named_run_settings
)


def _relative(setting: Setting) -> str:
    """A setting's path, made relative to the project (MSBuild paths are relative to their file)."""
    directory = directory_of(setting.path)
    return joined(directory, str(setting.value).replace("\\", "/"))


# coverlet's threshold types (#921), each on the granularity it gates: a method's coverage is no finer than lines.
_THRESHOLD_TYPES = {"line": Granularity.LINE, "branch": Granularity.BRANCH, "method": Granularity.LINE}
_PROPERTY = re.compile(rf"{MSBUILD_PROPERTY_OPTION}(.+)", re.IGNORECASE)
# MSBuild's escape of a comma, in either case.
_COMMA = re.compile("%2c", re.IGNORECASE)
_PAIR = re.compile(r"""\s*(\w+)=["']?(.+?)["']?""")


def _command_properties(argv: tuple[str, ...]) -> dict[str, str]:
    """The MSBuild properties a command line sets (`-p:Name=Value;Other=Value`), by lower-case name (`%2C`: comma)."""
    pairs = (pair for word in argv if (found := _PROPERTY.fullmatch(word)) for pair in found[1].split(";"))
    return {found[1].lower(): _COMMA.sub(",", found[2]) for found in map(_PAIR.fullmatch, pairs) if found}


def _coverlet_gates(threshold: str, types: str | None) -> Gates:
    """What coverlet's `threshold` (one value, or one per type) gates for its threshold `types` (all by default)."""
    kinds = [kind.strip().lower() for kind in (types or ",".join(_THRESHOLD_TYPES)).split(",")]
    values = [value.strip() for value in threshold.split(",") if threshold]
    values = [values[0]] * len(kinds) if len(values) == 1 else values
    paired = ((kind, values[index]) for index, kind in enumerate(kinds) if index < len(values))
    return gated_on(
        (_THRESHOLD_TYPES[kind], f"{kind}: {value}", value) for kind, value in paired if kind in _THRESHOLD_TYPES
    )


def _msbuild_gates(argv: tuple[str, ...], facts: Facts) -> tuple[Gates, list[Setting]]:
    """coverlet.msbuild's `Threshold` and `ThresholdType`: on the command line, or else the project's (read)."""
    given = _command_properties(argv)
    names = ("threshold", "thresholdtype")
    project = {setting.key.lower(): setting for setting in reversed(facts.where(Setting, tool="MSBuild"))}
    read = [project[name] for name in names if name in project and name not in given]
    values = {setting.key.lower(): str(setting.value) for setting in read} | given
    return _coverlet_gates(values.get("threshold", ""), values.get("thresholdtype")), read


def _coverlet(command: Command, facts: Facts) -> Run | None:
    """coverlet: its data collector (`--collect` or .runsettings), MSBuild `CollectCoverage=true`, or its console
    tool; the latter two fail below a threshold, the collector takes none."""
    words = resolved(command)
    if starts_with(words, ("coverlet",)):
        return _coverlet_console(words)
    if (argv := _dotnet_test(command)) is None:
        return None
    collectors = [*option_values(argv, "--collect"), *(word[10:] for word in argv if word.startswith("--collect:"))]
    if any(collector.strip("\"'").lower() == "xplat code coverage" for collector in collectors):
        return measured(Granularity.LINE, Granularity.BRANCH)
    (gated, ungated, unread), thresholds = _msbuild_gates(argv, facts)
    if _COLLECT_COVERAGE.search(" ".join(argv)):
        return reported(
            Granularity.LINE, Granularity.BRANCH, gated=gated, read=thresholds, ungated=ungated, unread=unread
        )
    project = [
        setting
        for setting in facts.where(Setting, tool="MSBuild", key="CollectCoverage")
        if str(setting.value).lower() == "true"
    ]
    added = _run_settings_collectors(command, facts)
    if project:  # coverlet.msbuild, set in the project
        read = [*project, *thresholds, *added]
        return measured(Granularity.LINE, Granularity.BRANCH, gated=gated, read=read, ungated=ungated, unread=unread)
    return measured(Granularity.LINE, Granularity.BRANCH, read=added) if added else None


def _coverlet_console(words: tuple[str, ...]) -> Run:
    """The `coverlet` tool: `--threshold` gates its `--threshold-type`s (all by default)."""
    threshold = (option_values(words, "--threshold") or [""])[-1]
    gated, ungated, unread = _coverlet_gates(threshold, ",".join(option_values(words, "--threshold-type")))
    return reported(Granularity.LINE, Granularity.BRANCH, gated=gated, ungated=ungated, unread=unread)


def _run_settings_collectors(command: Command, facts: Facts) -> list[Setting]:
    """coverlet's collector, added by the .runsettings a test run reads (named, or by `RunSettingsFilePath`)."""
    named = [_relative(setting) for setting in facts.where(Setting, tool="MSBuild", key="RunSettingsFilePath")]
    return [
        setting
        for setting in facts.settings("VSTest", paths=[*_named_run_settings(command), *named])
        if str(setting.value).lower() == "xplat code coverage"
    ]


def _microsoft_coverage(command: Command, _: Facts) -> Run | None:
    """Microsoft code coverage: `dotnet-coverage collect`, or Microsoft.Testing.Platform's `dotnet test --coverage`."""
    argv = resolved(command)
    collects = starts_with(argv, ("dotnet-coverage", "collect")) is not None
    if collects or (_dotnet_test(command) is not None and "--coverage" in argv):
        return measured(Granularity.LINE, Granularity.BRANCH)
    return None


COVERLET = coverage_tool(
    name="coverlet",
    languages=DOTNET_LANGUAGES,
    can={
        Granularity.LINE: 'dotnet test --collect "XPlat Code Coverage"',
        Granularity.BRANCH: 'dotnet test --collect "XPlat Code Coverage"',
    },
    measures=_coverlet,
    reads=("MSBuild", "VSTest"),
    gates={
        Granularity.LINE: "coverlet.msbuild's Threshold (/p:Threshold=80), or coverlet --threshold",
        Granularity.BRANCH: "coverlet.msbuild's Threshold with ThresholdType branch (the default types include it)",
    },
)


MICROSOFT_CODE_COVERAGE = coverage_tool(
    name="Microsoft code coverage",
    languages=DOTNET_LANGUAGES,
    can={Granularity.LINE: "dotnet-coverage collect", Granularity.BRANCH: "dotnet-coverage collect"},
    measures=_microsoft_coverage,
)


# Commands that restore packages, which NuGet audits during restore.
_RESTORES = frozenset({"restore", "build", "test", "pack", "publish", "run"})


def _nuget_audit(command: Command, facts: Facts) -> Run | None:
    """A restore with `<NuGetAuditMode>all</NuGetAuditMode>`, which also audits transitive packages."""
    argv = resolved(command)
    restores = starts_with(argv, ("msbuild",), ("MSBuild",), *(("dotnet", restore) for restore in _RESTORES))
    read = [
        found
        for found in facts.where(Setting, tool="MSBuild", key="NuGetAuditMode")
        if str(found.value).lower() == "all"
    ]
    return audited(read=read) if restores and read else None


def _list_vulnerable(command: Command, _facts: Facts) -> Run | None:
    argv = resolved(command)
    listing = starts(("dotnet", "list"), ("dotnet", "package", "list"))(command) and "package" in argv[1:4]
    return audited() if listing and "--vulnerable" in argv else None


AUDITORS = (
    auditor(
        name="NuGet audit of every package",
        languages=DOTNET_LANGUAGES,
        how="a restore with <NuGetAuditMode>all</NuGetAuditMode>",
        audits=_nuget_audit,
        reads=("MSBuild",),
    ),
    auditor(
        name="dotnet list package --vulnerable",
        languages=DOTNET_LANGUAGES,
        how="dotnet list package --vulnerable --include-transitive",
        audits=_list_vulnerable,
    ),
    *multi_ecosystem_audits(DOTNET_LANGUAGES),
)


ANALYZER_CONFIGURATION = (".editorconfig", ".globalconfig")


_SECURITY_SEVERITY = re.compile(r"\bdotnet_analyzer_diagnostic\.category-Security\.severity\s*=\s*(warning|error)\b")


# The severity of all analyzer diagnostics, or of one category.
_ANALYZER_SEVERITY = re.compile(
    r"^\s*(dotnet_analyzer_diagnostic\.(?:category-[\w-]+\.)?severity)\s*=\s*([\w-]+)", re.IGNORECASE
)
_SECTION = re.compile(r"^\s*\[(.*)\]\s*$")
_BRACES = re.compile(r"\{([^{}]*)\}")


def _analyzer_settings(path: str, text: str) -> Iterator[Setting]:
    """The Security category's severity, and analyzer severities that apply to every C# file: in an .editorconfig
    section matching all of them, or anywhere in a .globalconfig (upstream #477)."""
    yield from matched_settings("MSBuild", path, text, {"SecuritySeverity": (_SECURITY_SEVERITY, None)})
    every = PurePosixPath(path).name == ".globalconfig"
    for line in text.splitlines():
        if section := _SECTION.match(line):
            every = _every_csharp_file(section[1])
        elif every and (found := _ANALYZER_SEVERITY.match(line)):
            yield from settings("MSBuild", path, ((found[1], found[2].lower()),))


def _every_csharp_file(section: str) -> bool:
    """Whether an .editorconfig section matches every C# file below it, not one folder's (`[tests/**.cs]`)."""
    pattern = section.replace("**/", "").replace("**", "*")
    return any("/" not in name and fnmatchcase("Program.cs", name) for name in _alternatives(pattern))


def _alternatives(pattern: str) -> list[str]:
    """A glob's brace alternatives expanded (`*.{cs,vb}`: `*.cs` and `*.vb`)."""
    found = _BRACES.search(pattern)
    if found is None:
        return [pattern]
    return [pattern[: found.start()] + one + pattern[found.end() :] for one in found[1].split(",")]


ANALYZER_SETTINGS = SettingsReader(name="analyzer configuration", files=ANALYZER_CONFIGURATION, read=_analyzer_settings)


_SECURE = frozenset({"recommended", "all", "warning", "error"})


def _security_analysis(command: Command, facts: Facts) -> Run | None:
    """A build with the SDK's security analyzers turned up, or with Security Code Scan referenced."""
    if not builds_project(command):
        return None
    read = [
        found
        for found in facts.settings("MSBuild")
        if (found.key in ("AnalysisModeSecurity", "SecuritySeverity") and str(found.value).lower() in _SECURE)
        or (found.key == "PackageReference" and str(found.value).startswith("SecurityCodeScan"))
    ]
    return scanned(read=read) if read else None


SECURITY_SCANNERS = (
    scanner(
        name=".NET security analyzers",
        languages=DOTNET_LANGUAGES,
        how="<AnalysisModeSecurity>Recommended</AnalysisModeSecurity> (or Security Code Scan)",
        scans=unless_off(unless_off(_security_analysis, analyzers_off), category_off(".NET security analyzers")),
        reads=("MSBuild", "analyzer configuration"),
    ),
    *multi_language_scanners(DOTNET_LANGUAGES),
)


# lizard measures C# but not F#; no F# function length tool is known.
FUNCTION_LENGTH_LIMITERS = function_length_limiters(frozenset({CSHARP}))


FSHARPLINT = analyzer(
    name="FSharpLint",
    languages=frozenset({FSHARP}),
    how="dotnet fsharplint lint",
    analyses=lambda command, _facts: (
        analysed() if command.argv[:2] in (("fsharplint", "lint"), ("dotnet", "fsharplint")) else None
    ),
)


# C#'s `#pragma warning disable CS0168, CS0219`: the codes are the compiler's (and its analyzers'); none is every
# warning to the end of the file (#821).
PRAGMA_WARNING_DISABLE = Marker(
    tool="compiler",
    languages=frozenset({CSHARP}),
    pattern=re.compile(r"#\s*pragma\s+warning\s+disable\b(?P<codes>[^/\n]*)(?://(?P<reason>[^\n]*))?"),
)
