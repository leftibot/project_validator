""".NET (C# and F#): built with MSBuild and the dotnet CLI, judged by the .NET SDK versions CI runs.

The build reads analyzer, warning, coverage and audit settings from project files and Directory.Build.props, so they
count as CI configuration when CI builds the project.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from project_validator import policy_tables
from project_validator.ecosystems.model import BuildSystem, Ecosystem, input_named, subcommands, toolchain_patterns
from project_validator.facts import Command, ConfigurationFile, Facts, Origin, Setting, Unknown, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import program
from project_validator.facts.axes import versions_axis
from project_validator.facts.dependencies import PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.licenses import declared_license_reader
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.paths import directory_of
from project_validator.facts.scopes import Reached, joined, reached_below
from project_validator.facts.tools import BY_SETTINGS, Claim, Definition, Run, unless_off

CSHARP = "C#"


FSHARP = "F#"


DOTNET_LANGUAGES = frozenset({CSHARP, FSHARP})


PROJECT_FILES = ("*.csproj", "*.fsproj")


# MSBuild reads these beside (or above) every project.
SHARED_SETTINGS = ("Directory.Build.props", "Directory.Build.targets", "Directory.Packages.props")


SETTINGS_FILES = (*PROJECT_FILES, *SHARED_SETTINGS)


def _is_build_output(directory: Path) -> bool:
    """`bin/` and `obj/` beside a project file hold its build output."""
    if directory.name not in {"bin", "obj"}:
        return False
    return any(fnmatchcase(entry.name, glob) for entry in directory.parent.iterdir() for glob in PROJECT_FILES)


MSBUILD = BuildSystem(
    name="MSBuild",
    files=(*PROJECT_FILES, "*.sln", "*.slnx", *SHARED_SETTINGS, "global.json"),
    is_build_tree=_is_build_output,
)


RUNS_BUILD = re.compile(r"\bdotnet\s+(?:build|test|publish|pack|run|restore)\b")


# The option that sets MSBuild properties: `-p:`, `/p:`, `-property:`, `--property:`.
MSBUILD_PROPERTY_OPTION = r"(?:--|[-/])p(?:roperty)?:"


# The compiler's warning level, a property or `-p:WarningLevel=` (#870): the core of compiler-warnings reads it.
WARNING_LEVEL = "WarningLevel"
# What an unresolved level hides: only compiler-warnings reads it, not every check of the MSBuild settings.
WARNING_LEVEL_SETTINGS = "MSBuild warning level"
WARNING_LEVEL_OPTION = re.compile(rf"{MSBUILD_PROPERTY_OPTION}{WARNING_LEVEL}=([^\s;]+)", re.IGNORECASE)


def level_of(value: object) -> int | None:
    """A warning level's number; None when the reader does not resolve it (`$(Level)`, `$LEVEL`)."""
    text = str(value).strip()
    return int(text) if text.isdigit() else None


def unresolved_level(subject: str, value: object, origin: Origin) -> Iterator[Unknown]:
    """An unknown for a warning level the reader does not resolve: it may lower the defaults (#870)."""
    if level_of(value) is None:
        reason = f"WarningLevel is {value}, which the reader does not resolve: it may lower the default warnings"
        yield Unknown(origin=origin, subject=subject, reason=reason, hides="settings", tools=(WARNING_LEVEL_SETTINGS,))


def msbuild_property(name: str, values: str) -> str:
    """An MSBuild property set to one of `values`, in a project file or on the command line."""
    return rf"<{name}>\s*(?:{values})\s*</{name}>|{MSBUILD_PROPERTY_OPTION}{name}=(?:{values})\b"


# Warnings as errors, in a project file or on the command line.
ERRORS_OPTION = rf"{msbuild_property('TreatWarningsAsErrors', 'true')}|(?<![\w-])[-/]{{1,2}}warnaserror(?![\w:-])"
_WARNINGS_AS_ERRORS = re.compile(ERRORS_OPTION, re.IGNORECASE)
# Each analyzer's rules and categories (policy/inert_commands.toml `msbuild_rules`).
_RULES: dict[str, dict[str, list[str]]] = policy_tables.load("inert_commands")["msbuild_rules"]
# The rules a command line makes errors: `-warnaserror:RCS1001;CA2000`, `-p:WarningsAsErrors=RCS1001`.
_RULES_AS_ERRORS = re.compile(
    r"""(?<![\w-])[-/]{1,2}(?:warnaserror\+?:|p(?:roperty)?:WarningsAsErrors=)["']?([^"'\s]+)""", re.IGNORECASE
)
_SEVERITY = re.compile(
    r"dotnet_(?:analyzer_diagnostic\.(?:category-(?P<category>[\w-]+)\.)?|diagnostic\.(?P<id>\w+)\.)severity"
)


def only_warns(tool: str, command: Command, facts: Facts, reached: Reached | None) -> str:
    """Why a build cannot fail on `tool`'s findings, which stay warnings: unless warnings, or one of its rules
    (`-warnaserror:RCS1001`, `<WarningsAsErrors>`), are errors on the command line or for every project the run
    reaches; or .editorconfig, for the projects below its folder, sets every diagnostic, `tool`'s category or one of its
    rules to error (#964). Else ""."""
    line, rules = " ".join(resolved(command)), _RULES[tool]
    if _WARNINGS_AS_ERRORS.search(line) or any(_names_rule(ids, rules) for ids in _RULES_AS_ERRORS.findall(line)):
        return ""
    named = facts.where(Setting, tool="MSBuild", key="WarningsAsErrors")
    found = [
        *facts.where(Setting, tool="MSBuild warning settings", key="TreatWarningsAsErrors"),
        *(setting for setting in named if _names_rule(str(setting.value), rules)),
    ]
    severities = [setting for setting in facts.settings("MSBuild") if _at_error(setting, rules)]
    covered = joined(
        [
            *(projects_reached(setting.path, facts) for setting in found),
            *(reached_below("MSBuild", facts, directory_of(setting.path), below=True) for setting in severities),
        ]
    )
    wanted = reached or reached_below("MSBuild", facts, ".", below=True)
    if covered is not None and wanted.targets <= covered.targets:
        return ""
    return "its findings stay warnings: set its rules to error in .editorconfig, or treat warnings as errors"


def _at_error(setting: Setting, rules: Mapping[str, list[str]]) -> bool:
    """Whether `setting` sets every diagnostic, or one of `rules`' categories or rules, to error."""
    severity = _SEVERITY.fullmatch(setting.key)
    if severity is None or str(setting.value).strip().lower() != "error":
        return False
    rule, category = severity["id"], severity["category"]
    if rule is not None:
        return _is_rule(rule, rules)
    return category is None or category in rules["categories"]


def _names_rule(ids: str, rules: Mapping[str, list[str]]) -> bool:
    """Whether a list of rule IDs (`$(WarningsAsErrors);RCS1001,CA2000`) names one of `rules`'."""
    return any(_is_rule(rule, rules) for rule in re.split(r"[\s;,]+", ids) if rule)


def _is_rule(rule: str, rules: Mapping[str, list[str]]) -> bool:
    """Whether `rule` (`RCS1001`) is one of `rules`': one of its IDs, or a prefix's followed by digits."""
    return any(rule == each or re.fullmatch(rf"{each}\d+", rule) for each in rules["ids"])


# The commands that build a project, and so run the analyzers its packages add.
_BUILDS = frozenset({"build", "test", "pack", "publish", "run", "msbuild"})


def builds_project(command: Command) -> bool:
    """Whether a command builds a project, so runs its analyzers; `--no-build` does not."""
    argv = resolved(command)
    return program(argv) in ("msbuild", "MSBuild") or (
        program(argv) == "dotnet" and argv[1:2] != () and argv[1] in _BUILDS and "--no-build" not in argv
    )


def _set_to(facts: Facts, table: Mapping[str, str]) -> list[Setting]:
    """The MSBuild properties set to `table`'s value for them, case-insensitively, also as a list item."""
    return [
        found
        for found in facts.settings("MSBuild")
        if found.key in table and table[found.key] in {item.strip().lower() for item in _ITEMS.split(str(found.value))}
    ]


_ITEMS = re.compile(r"[;,]")


def _csharp_projects(facts: Facts) -> set[str]:
    return {found.path for found in facts.of(ConfigurationFile) if found.path.endswith(".csproj")}


def analyzers_off(_command: Command, facts: Facts) -> str:
    """Why a build runs no analyzer: every C# project has `msbuild_analyzers_off` set in scope; else ""."""
    return _off_everywhere(
        facts, policy_tables.load("inert_commands")["msbuild_analyzers_off"], "turn every analyzer off"
    )


def code_style_off(_command: Command, facts: Facts) -> str:
    """Why a build checks no code style for EnforceCodeStyleInBuild: every C# project has `msbuild_code_style_off`
    set in scope; else "" (#870)."""
    return _off_everywhere(
        facts, policy_tables.load("inert_commands")["msbuild_code_style_off"], "turn the code-style rules off"
    )


def category_off(tool: str) -> Callable[[Command, Facts], str]:
    """Why `tool`'s analyzers check nothing: every C# project's .editorconfig sets their category (from
    `msbuild_categories_off`) to none; else "" (upstream #477)."""

    def why(_command: Command, facts: Facts) -> str:
        category = policy_tables.load("inert_commands")["msbuild_categories_off"][tool]
        return _off_everywhere(facts, {_category(category): "none"}, f"turn the {category} category off")

    return why


def _category(name: str) -> str:
    """The setting for an analyzer category's severity (see `dotnet.tools.ANALYZER_SETTINGS`)."""
    return f"dotnet_analyzer_diagnostic.category-{name}.severity"


def _off_everywhere(facts: Facts, table: Mapping[str, str], what: str) -> str:
    """Why every C# project has a setting from `table` in scope, saying `what` it does; else ""."""
    off = _set_to(facts, table)
    projects = _csharp_projects(facts)
    if not off or not projects or not all(any(_covers(found.path, project) for found in off) for project in projects):
        return ""
    return f"{BY_SETTINGS}{what}: " + "; ".join(
        dict.fromkeys(f"{found.path} {found.key} = {found.value}" for found in off)
    )


# An analyzer category's severity setting (see `_category`).
_CATEGORY = re.compile(r"dotnet_analyzer_diagnostic\.category-([\w-]+)\.severity")


def categories_off(setting: Setting, facts: Facts) -> str:
    """The analyzer categories turned off for projects `setting` applies to, which narrow it without cancelling it;
    else "" (upstream #477)."""
    projects = [project for project in _csharp_projects(facts) if _covers(setting.path, project)]
    return "; ".join(
        dict.fromkeys(
            f"{found.path} turns the {category[1]} category off ({found.key} = {found.value})"
            for found in facts.settings("MSBuild")
            if (category := _CATEGORY.fullmatch(found.key))
            and str(found.value) == "none"
            and any(_covers(found.path, project) for project in projects)
        )
    )


def cancelled_by(requirement: str) -> Callable[[Setting, Facts], str]:
    """Why a setting met for `requirement` is cancelled: every C# project it applies to has a property from
    `msbuild_cancels` in scope (`RunAnalyzers` false cancels `AnalysisMode` All); else "" (upstream #477, #481)."""

    def why(setting: Setting, facts: Facts) -> str:
        off = _set_to(facts, policy_tables.load("inert_commands")["msbuild_cancels"].get(requirement, {}))
        covering = [
            [found for found in off if _covers(found.path, project)]
            for project in _csharp_projects(facts)
            if _covers(setting.path, project)
        ]
        if not covering or not all(covering):
            return ""
        return "; ".join(
            dict.fromkeys(f"{found.path} sets {found.key} = {found.value}" for by in covering for found in by)
        )

    return why


# Files whose settings apply to every project below their folder (upstream #477): MSBuild's shared settings (#910)
# and the analyzer configuration files.
_ABOVE = frozenset({*SHARED_SETTINGS, ".editorconfig", ".globalconfig"})


def _covers(path: str, project: str) -> bool:
    """Whether settings in `path` apply to `project`: its own file, or one of `_ABOVE` above it."""
    if path == project:
        return True
    folder = PurePosixPath(path).parent
    return PurePosixPath(path).name in _ABOVE and (str(folder) == "." or PurePosixPath(project).is_relative_to(folder))


def projects_reached(path: str, facts: Facts) -> Reached:
    """A project file's settings reach that project; Directory.Build.props (and the other files MSBuild reads above
    every project) the projects below it."""
    if PurePosixPath(path).name in SHARED_SETTINGS:
        return reached_below("MSBuild", facts, directory_of(path), below=True)
    return Reached("MSBuild", frozenset({path}))


def _references(facts: Facts, prefix: str) -> list[Setting]:
    references = facts.where(Setting, tool="MSBuild", key="PackageReference")
    return [found for found in references if str(found.value).lower().startswith(prefix.lower())]


def _analyzer_package(prefix: str) -> Claim:
    """An analyzer NuGet package, which runs on every build of the projects referencing it; a build fails on its
    findings only as only_warns says (#964)."""

    def analyses(command: Command, facts: Facts) -> Run | None:
        if not builds_project(command) or not (read := _references(facts, prefix)):
            return None
        reached = joined(projects_reached(found.path, facts) for found in read)
        return replace(analysed(read=read, advisory=only_warns(prefix, command, facts, reached)), reached=reached)

    return analyses


def _analyzer_definition(prefix: str) -> Definition:
    return Definition(found=lambda facts: (found.path for found in _references(facts, prefix)), scope=projects_reached)


# The SDK's own analyzers count as compiler warnings; static analysis needs an extra package.
DOTNET_ANALYZERS = tuple(
    analyzer(
        name=name,
        languages=frozenset({CSHARP}),
        how=name,
        analyses=unless_off(_analyzer_package(prefix), analyzers_off),
        rules=_analyzer_definition(prefix),
        reads=("MSBuild",),
    )
    for name, prefix in (
        ("Roslynator", "Roslynator"),
        ("SonarAnalyzer", "SonarAnalyzer"),
        ("StyleCop.Analyzers", "StyleCop.Analyzers"),
        ("Meziantou.Analyzer", "Meziantou.Analyzer"),
    )
)


PACKAGE_REFERENCE = re.compile(r"<PackageReference\b")


LOCKFILE = "packages.lock.json"


NUGET_DEPENDENCIES = manifest_reader(
    name="NuGet package references",
    manager="NuGet",
    files=SETTINGS_FILES,
    declares=lambda _path, text: bool(PACKAGE_REFERENCE.search(text)),
)


NUGET_LOCKFILES = lockfile_reader(manager="NuGet", files=(LOCKFILE,))


NUGET_PACKAGES = PackageManager(
    name="NuGet",
    languages=DOTNET_LANGUAGES,
    lock_hint="set <RestorePackagesWithLockFile>true</RestorePackagesWithLockFile>, commit the packages.lock.json "
    "files, and restore them in CI with --locked-mode",
)


PACKAGE_LICENSE = re.compile(r"<PackageLicenseExpression>\s*([^<]+?)\s*</PackageLicenseExpression>")


def _package_license(text: str) -> str | None:
    return match[1] if (match := PACKAGE_LICENSE.search(text)) else None


PACKAGE_LICENSE_EXPRESSION = declared_license_reader(
    name="PackageLicenseExpression", files=SETTINGS_FILES, languages=DOTNET_LANGUAGES, declared=_package_license
)


BUILD_OUTPUT = BuildOutput(
    languages=DOTNET_LANGUAGES,
    name="bin/ and obj/",
    globs=ignored_at_top_level(r"\[Bb\]in|\[Oo\]bj|bin|obj"),
    paths=directories("bin", "obj"),
    hint="consider ignoring bin/ and obj/ (the dotnet new gitignore template does)",
    # bin/ often holds scripts; obj/ and assemblies are .NET's own.
    artifacts=("obj/", "*.dll", "*.pdb", "*.nupkg"),
)


_SDK_VERSION = r"(\d+\.\d+(?:\.[\dx]+)?|\d+\.x)"


DOTNET = Ecosystem(
    label=".NET",
    links={
        ".NET": "https://dotnet.microsoft.com/",
        "C#": "https://learn.microsoft.com/en-us/dotnet/csharp/",
        "F#": "https://fsharp.org/",
    },
    languages=frozenset({CSHARP, FSHARP}),
    build_systems=(MSBUILD,),
    source_suffixes={".cs": CSHARP, ".fs": FSHARP, ".fsi": FSHARP},
    # F# scripts and Razor views belong to .NET but name no language.
    ambiguous_suffixes={".fsx": None, ".razor": None, ".cshtml": None},
    toolchain=toolchain_patterns(
        ".NET SDK",
        version=_SDK_VERSION,
        inputs=("dotnet-version",),
        images=("mcr.microsoft.com/dotnet/sdk",),
        programs=subcommands("dotnet", "build", "test", "restore", "publish", "pack", "run", "format"),
        setup=("dotnet",),
        steps=(("actions/setup-dotnet", input_named("dotnet-version")),),
    ),
)


DOTNET_SDK_VERSIONS = versions_axis(".NET SDK version", ".NET SDK", DOTNET_LANGUAGES)
