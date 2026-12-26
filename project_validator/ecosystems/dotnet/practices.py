""".NET's practices: the MSBuild settings asked for, and their wording."""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import partial

from project_validator import policy_tables
from project_validator.ecosystems.dotnet import (
    CSHARP,
    DOTNET_LANGUAGES,
    FSHARP,
    PROJECT_FILES,
    SETTINGS_FILES,
    WARNING_LEVEL,
    WARNING_LEVEL_OPTION,
    WARNING_LEVEL_SETTINGS,
    builds_project,
    cancelled_by,
    categories_off,
    level_of,
    msbuild_property,
    projects_reached,
)
from project_validator.facts import Command, ConfigurationFile, Facts, Setting, resolved
from project_validator.facts.practices import (
    Evidence,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    ci_texts,
    kept_defaults,
    required,
    requirement_reader,
)
from project_validator.facts.scopes import Reached, package_reader
from project_validator.text import Pattern, pattern

ANALYSIS_MODE = Pattern(
    "AnalysisMode Recommended or All",
    re.compile(
        r"<AnalysisMode>\s*(?:Recommended|All)\s*</AnalysisMode>"
        r"|<AnalysisLevel>\s*[\w.]*-?(?:recommended|all)\s*</AnalysisLevel>",
        re.IGNORECASE,
    ),
)


NULLABLE = Pattern("Nullable enable", re.compile(msbuild_property("Nullable", "enable"), re.IGNORECASE))


# The .NET analyzers do not analyze F#; its compiler has warnings to turn on.
FSHARP_WARNINGS = Pattern("F# --warnon", re.compile(r"<WarnOn>[^<]+</WarnOn>|--warnon:\S+", re.IGNORECASE))


# Each is cancelled by its properties in policy/inert_commands.toml `msbuild_cancels` (upstream #477, #481).
_CSHARP_WARNINGS = (
    # A category turned off narrows these, which still count for the other categories (upstream #477).
    *(required(found, cancelled=cancelled_by(found.name), noted=categories_off) for found in (ANALYSIS_MODE,)),
    required(NULLABLE, cancelled=cancelled_by(NULLABLE.name)),
)


_FSHARP_WARNINGS = (required(FSHARP_WARNINGS),)


_DOTNET_WARNINGS_AS_ERRORS = (
    required(
        pattern(
            "TreatWarningsAsErrors",
            rf"{msbuild_property('TreatWarningsAsErrors', 'true')}|(?<![\w-])[-/]{{1,2}}warnaserror(?![\w:-])",
        )
    ),
)


DOTNET_WARNING_SETTINGS = requirement_reader(
    "MSBuild warning settings", SETTINGS_FILES, (*_CSHARP_WARNINGS, *_FSHARP_WARNINGS, *_DOTNET_WARNINGS_AS_ERRORS)
)


MSBUILD_PROJECTS = package_reader("MSBuild", PROJECT_FILES)


# The compilers' default warning levels (policy/warning_cores.toml `[dotnet]`), by language.
_LEVELS: dict[str, int] = policy_tables.load("warning_cores")["dotnet"]["default_warning_levels"]
_PROJECT_FILE = {CSHARP: ".csproj", FSHARP: ".fsproj"}
# A CI command that compiles a project.
_COMPILES = re.compile(r"\b(?:dotnet\s+(?:build|test|pack|publish|run|msbuild)|msbuild)\b", re.IGNORECASE)


def _kept(language: str, value: object) -> bool:
    """Whether a warning level keeps the language's defaults; one the reader does not resolve may not (#870)."""
    level = level_of(value)
    return level is not None and level >= _LEVELS[language]


def _below(language: str, value: object) -> bool:
    """Whether a warning level is known to lower the language's defaults."""
    level = level_of(value)
    return level is not None and level < _LEVELS[language]


def _lowered_on(language: str, command: Command) -> bool:
    """Whether a build's command line gives a warning level not known to keep `language`'s defaults."""
    words = resolved(command)
    return any(not _kept(language, found[1]) for word in words for found in WARNING_LEVEL_OPTION.finditer(word))


def _levels(facts: Facts) -> list[Setting]:
    return [found for found in facts.settings("MSBuild") if found.key == WARNING_LEVEL]


def _lowering(language: str, facts: Facts) -> Iterator[str]:
    """The files known to lower `language`'s defaults, named where the core is missing; an unresolved level is an
    unknown."""
    return (found.path for found in _levels(facts) if _below(language, found.value))


def _defaults(language: str, facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    """The core of `language`'s compiler-warnings: its compiler's default warnings, in each project file of its CI
    builds, where no `<WarningLevel>` below the default reaches the project (#870)."""
    matched = ci_texts(facts).matching(_COMPILES)  # pragma: no mutate (hints narrow the search only)
    compiles = [found for found in matched if isinstance(found, Command) and builds_project(found)]
    if all(_lowered_on(language, command) for command in compiles):
        return
    off = [found.path for found in _levels(facts) if not _kept(language, found.value)]
    lowered = {target for path in off for target in projects_reached(path, facts).targets}
    projects = dict.fromkeys(
        found.path for found in facts.of(ConfigurationFile) if found.path.endswith(_PROJECT_FILE[language])
    )
    units = [(path, Reached("MSBuild", frozenset({path}))) for path in projects]
    yield from kept_defaults(units, lowered, lowering=bool(off))


_CSHARP_DEFAULTS, _FSHARP_DEFAULTS = (
    Requirement(
        name=f"{language}'s default warnings",
        found=partial(_defaults, language),
        lacking=partial(_lowering, language),
    )
    for language in (CSHARP, FSHARP)
)


# The .NET analyzers cover C# only.
CSHARP_WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=frozenset({CSHARP}),
    requirements=always(_CSHARP_DEFAULTS, *_CSHARP_WARNINGS),
    reads=(DOTNET_WARNING_SETTINGS.name, "MSBuild", WARNING_LEVEL_SETTINGS),
    scope=projects_reached,
    words=Wording(
        kind="C# warning settings",
        hint=f"build in CI without a <WarningLevel> below {_LEVELS[CSHARP]}, and set <AnalysisMode>All</AnalysisMode> "
        "and <Nullable>enable</Nullable> in Directory.Build.props",
    ),
)


FSHARP_WARNINGS_PRACTICE = Practice(
    name=PracticeName.WARNINGS,
    languages=frozenset({FSHARP}),
    requirements=always(_FSHARP_DEFAULTS, *_FSHARP_WARNINGS),
    reads=(DOTNET_WARNING_SETTINGS.name, "MSBuild", WARNING_LEVEL_SETTINGS),
    scope=projects_reached,
    words=Wording(
        kind="F# warning settings",
        hint=f"build in CI without a <WarningLevel> below {_LEVELS[FSHARP]}, and turn on F# warnings with <WarnOn> "
        "(or --warnon:)",
    ),
)


WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=DOTNET_LANGUAGES,
    requirements=always(*_DOTNET_WARNINGS_AS_ERRORS),
    any_one=True,
    reads=(DOTNET_WARNING_SETTINGS.name,),
    scope=projects_reached,
    words=Wording(
        kind="warnings as errors",
        searched="the MSBuild settings or CI configuration",
        hint="set <TreatWarningsAsErrors>true</TreatWarningsAsErrors> in Directory.Build.props",
    ),
)
