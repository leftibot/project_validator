"""JVM static analyzers: SpotBugs, PMD, Checkstyle and detekt, run by goals, tasks or build plugins, and Error Prone,
which runs on every compiling build."""

from __future__ import annotations

import re
from collections.abc import Iterator

from project_validator.ecosystems.jvm import (
    GRADLE_PLUGIN,
    JAVA,
    JVM_LANGUAGES,
    KOTLIN,
    POM,
    Wiring,
    build_steps,
    plugin_definition,
    plugin_run,
)
from project_validator.facts import Command, Fact, Facts, Setting, Unknown
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import (
    SettingsReader,
    matched_settings,
    settings,
    xml_root,
    yaml_settings,
)
from project_validator.facts.suppressions import Marker
from project_validator.facts.tools import Claim, Definition, Run, Tool, defined_by, either, starts, when
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners


def _wired(wiring: Wiring) -> Claim:
    return plugin_run(wiring, lambda read: analysed(read=read))


def _goal(plugin: str, goal: str = "check") -> re.Pattern[str]:
    """`plugin:goal`, by Maven prefix (`pmd:check`) or coordinates."""
    return re.compile(rf"(?:[\w.-]+:)?(?:maven-)?{plugin}(?:-maven-plugin)?(?::[^:]+)?:{goal}")


SPOTBUGS = analyzer(
    name="SpotBugs",
    languages=JVM_LANGUAGES,
    how="SpotBugs (spotbugs-maven-plugin bound to check, or the com.github.spotbugs Gradle plugin)",
    analyses=_wired(
        Wiring(
            report=re.compile(rf"{_goal('spotbugs').pattern}|spotbugs\w*"),
            maven_plugin="spotbugs-maven-plugin",
            bound_goal=re.compile("check"),
            gradle_plugin="com.github.spotbugs",
        )
    ),
    rules=plugin_definition("spotbugs-maven-plugin", "com.github.spotbugs"),
    reads=("Maven", "Gradle"),
)
PMD = analyzer(
    name="PMD",
    languages=frozenset({JAVA}),
    how="PMD (maven-pmd-plugin bound to check, or Gradle's pmd plugin)",
    analyses=either(
        _wired(
            Wiring(
                report=re.compile(rf"{_goal('pmd').pattern}|pmd\w*"),
                maven_plugin="maven-pmd-plugin",
                bound_goal=re.compile("check"),
                gradle_plugin="pmd",
            )
        ),
        lambda command, _facts: analysed() if command.argv[:2] == ("pmd", "check") else None,
    ),
    rules=plugin_definition("maven-pmd-plugin", "pmd"),
    reads=("Maven", "Gradle"),
)


def _read_checkstyle(path: str, text: str) -> Iterator[Fact]:
    """A Checkstyle configuration's modules, and their properties keyed `module.property` (`MethodLength.max`)."""
    root = xml_root("Checkstyle", path, text)
    if isinstance(root, Unknown):
        yield root
        return
    names = tuple(module.get("name", "") for module in root.iter("module"))
    yield from settings("Checkstyle", path, (("modules", names),))
    properties = (
        (f"{module.get('name', '')}.{found.get('name', '')}", found.get("value", ""))
        for module in root.iter("module")
        for found in module.findall("property")
    )
    yield from settings("Checkstyle", path, properties)


CHECKSTYLE_SETTINGS = SettingsReader(
    name="Checkstyle", files=("*checkstyle*.xml", "*Checkstyle*.xml"), read=_read_checkstyle
)
# Modules that analyse no code: structure, filters, and nohttp (which flags http:// URLs).
_NOT_ANALYSIS = frozenset(
    {"Checker", "TreeWalker", "SuppressionFilter", "SuppressWarningsFilter", "SuppressWarningsHolder"}
    | {"SuppressionCommentFilter", "SuppressWithNearbyCommentFilter", "BeforeExecutionExclusionFileFilter"}
    | {"NoHttpCheck"}
)
_CHECKSTYLE_RUNS = _wired(
    Wiring(
        report=re.compile(rf"{_goal('checkstyle').pattern}|checkstyle\w*"),
        maven_plugin="maven-checkstyle-plugin",
        bound_goal=re.compile("check"),
        gradle_plugin="checkstyle",
    )
)


def _checkstyle_analyses(command: Command, facts: Facts) -> Run | None:
    """A Checkstyle run, unless every configuration holds only modules that analyse no code."""
    configurations = [setting.value for setting in facts.where(Setting, tool="Checkstyle", key="modules")]
    if configurations and all(_analyses_nothing(modules) for modules in configurations):
        return None
    return _CHECKSTYLE_RUNS(command, facts)


def _analyses_nothing(modules: object) -> bool:
    """Whether a configuration's modules (by short or full name) analyse no code."""
    return isinstance(modules, tuple) and {str(name).rpartition(".")[2] for name in modules} <= _NOT_ANALYSIS


def _checkstyle_rules(facts: Facts) -> Iterator[str]:
    """The Checkstyle configurations with a module that analyses code."""
    for setting in facts.where(Setting, tool="Checkstyle", key="modules"):
        if not _analyses_nothing(setting.value):
            yield setting.path


CHECKSTYLE = analyzer(
    name="Checkstyle",
    languages=frozenset({JAVA}),
    how="Checkstyle (maven-checkstyle-plugin bound to check, or Gradle's checkstyle plugin)",
    analyses=_checkstyle_analyses,
    rules=Definition(found=_checkstyle_rules),
    reads=("Maven", "Gradle"),
)
DETEKT_SETTINGS = SettingsReader(
    name="detekt",
    files=("detekt.yml", "detekt-config.yml", "config/detekt/detekt.yml"),
    read=lambda path, text: yaml_settings("detekt", path, text),
)
DETEKT = analyzer(
    name="detekt",
    languages=frozenset({KOTLIN}),
    how="detekt (the io.gitlab.arturbosch.detekt Gradle plugin, run by gradle check)",
    analyses=either(
        _wired(
            Wiring(
                report=re.compile(r"detekt\w*"),
                maven_plugin="detekt-maven-plugin",
                bound_goal=re.compile("check"),
                gradle_plugin="io.gitlab.arturbosch.detekt",
            )
        ),
        # detekt's command-line runner (`detekt-cli`, upstream #471).
        when(starts(("detekt",), ("detekt-cli",)), analysed),
    ),
    rules=defined_by(files=("detekt",)),
    reads=("Maven", "Gradle"),
)


def _method_length_module(facts: Facts) -> list[Setting]:
    return [setting for setting in facts.settings("Checkstyle") if "MethodLength" in _names(setting)]


def _names(setting: Setting) -> tuple[object, ...]:
    return setting.value if isinstance(setting.value, tuple) else ()


def _long_method(facts: Facts, *, on: bool) -> list[Setting]:
    """The detekt settings that turn LongMethod off, or (if none do) its settings when `on`."""
    found = facts.settings("detekt")
    off = [setting for setting in found if setting.key in _LONG_METHOD_OFF and setting.value is False]
    if not on or off:
        return [] if on else off
    return [setting for setting in found if setting.key.startswith("complexity.LongMethod.")]


_LONG_METHOD_OFF = frozenset({"complexity.LongMethod.active", "complexity.active"})
METHOD_LENGTH = limiter(
    name="Checkstyle's MethodLength",
    languages=frozenset({JAVA}),
    how="Checkstyle with its MethodLength check",
    runs=_CHECKSTYLE_RUNS,
    rule=Rule(
        describe="the MethodLength module in the Checkstyle configuration",
        enabled=_method_length_module,
        unlimited=unlimited("Checkstyle", {"MethodLength.max": None}),
    ),
    reads=("Maven", "Gradle", "Checkstyle"),
)
# detekt's LongMethod rule is active by default.
LONG_METHOD = limiter(
    name="detekt's LongMethod",
    languages=frozenset({KOTLIN}),
    how="detekt",
    runs=DETEKT.claims,
    rule=Rule(
        describe="LongMethod active in the detekt configuration",
        enabled=lambda facts: _long_method(facts, on=True),
        disabled=lambda facts: _long_method(facts, on=False),
        default=True,
        unlimited=unlimited("detekt", {"complexity.LongMethod.threshold": None}),
    ),
    reads=("Maven", "Gradle", "detekt"),
)
# lizard measures Java and Kotlin, not Groovy.
FUNCTION_LENGTH_LIMITERS = (METHOD_LENGTH, LONG_METHOD, *function_length_limiters(frozenset({JAVA, KOTLIN})))

# Error Prone, a compiler plugin: on Maven's processor path or arguments, or the net.ltgt.errorprone Gradle plugin.
# Matched by regex until build files are parsed.
_ERROR_PRONE_GRADLE = GRADLE_PLUGIN.format(re.escape("net.ltgt.errorprone"))
_ERROR_PRONE = re.compile(rf"\berror_prone_core\b|-Xplugin:ErrorProne\b|{_ERROR_PRONE_GRADLE}")
_COMPILES = {
    "maven": frozenset({"compile", "test-compile", "test", "package", "verify", "install", "deploy"}),
    "gradle": frozenset({"build", "check", "test", "assemble", "classes", "compileJava", "jar"}),
}


def _read_error_prone(path: str, text: str) -> Iterator[Fact]:
    return matched_settings("Error Prone", path, text, {"enabled": (_ERROR_PRONE, True)})


ERROR_PRONE_SETTINGS = SettingsReader(
    name="Error Prone", files=(POM, "*.gradle", "*.gradle.kts"), read=_read_error_prone
)


def _error_prone(command: Command, facts: Facts) -> Run | None:
    found = build_steps(command)
    if found is None or not set(found[1]) & _COMPILES[found[0]]:
        return None
    read = facts.where(Setting, tool="Error Prone")
    return analysed(read=read) if read else None


ERROR_PRONE = analyzer(
    name="Error Prone",
    languages=frozenset({JAVA}),
    how="Error Prone (a compiler plugin, run by every build)",
    analyses=_error_prone,
    rules=defined_by(settings=("Error Prone",)),
    reads=("Error Prone",),
)

# SpotBugs and PMD security rules, matched by regex until build files are parsed.
_FIND_SECURITY_BUGS = re.compile(r"\bfindsecbugs-plugin\b|\bcom\.h3xstream\.findsecbugs\b")
_PMD_SECURITY_RULES = re.compile(r"\bcategory/java/security\.xml\b")
JVM_SECURITY_SETTINGS = SettingsReader(
    name="JVM security rules",
    files=(POM, "*.gradle", "*.gradle.kts"),
    read=lambda path, text: matched_settings(
        "JVM security rules",
        path,
        text,
        {"Find Security Bugs": (_FIND_SECURITY_BUGS, True), "PMD security rules": (_PMD_SECURITY_RULES, True)},
    ),
)


def _with_rules(analyser: Tool, rules: str) -> Claim:
    """A run of `analyser` whose build configures its security `rules`."""

    def scans(command: Command, facts: Facts) -> Run | None:
        run = analyser.claims(command, facts)
        read = facts.where(Setting, tool="JVM security rules", key=rules)
        return scanned(read=(*run.read, *read)) if run is not None and read else None

    return scans


SECURITY_SCANNERS = (
    scanner(
        name="Find Security Bugs",
        languages=JVM_LANGUAGES,
        how="Find Security Bugs (the findsecbugs-plugin of SpotBugs)",
        scans=_with_rules(SPOTBUGS, "Find Security Bugs"),
        reads=("Maven", "Gradle", "JVM security rules"),
    ),
    scanner(
        name="PMD security rules",
        languages=frozenset({JAVA}),
        how="PMD with category/java/security.xml",
        scans=_with_rules(PMD, "PMD security rules"),
        reads=("Maven", "Gradle", "JVM security rules"),
    ),
    *multi_language_scanners(JVM_LANGUAGES),
)

SUPPRESS_WARNINGS = Marker(
    tool="Error Prone",
    languages=frozenset({JAVA}),
    pattern=re.compile(r"@SuppressWarnings\s*\((?P<codes>[^)]*)\)(?:[^\n]*?//(?P<reason>[^\n]*))?"),
)
# Kotlin's `@Suppress("MagicNumber")` and `@file:Suppress(…)`, which detekt and the compiler honour (#821).
KOTLIN_SUPPRESS = Marker(
    tool="detekt",
    languages=frozenset({KOTLIN}),
    pattern=re.compile(r"@(?:file:)?Suppress\s*\((?P<codes>[^)]*)\)(?:[^\n]*?//(?P<reason>[^\n]*))?"),
)
