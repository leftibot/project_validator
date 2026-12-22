"""JVM tools: test runners, coverage, formatters and auditors, and the build settings they read."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from xml.etree import ElementTree

from project_validator.ecosystems.jvm import (
    GRADLE_PLUGIN,
    JAVA,
    JVM_LANGUAGES,
    KOTLIN,
    POM,
    STRICT_CHECKSUMS,
    Wiring,
    build_steps,
    plugin_definition,
    plugin_run,
    undeclared,
    wired_run,
)
from project_validator.ecosystems.jvm.coverage_limits import JACOCO as JACOCO_NAME
from project_validator.ecosystems.jvm.coverage_limits import KOVER as KOVER_NAME
from project_validator.ecosystems.jvm.coverage_limits import gradle_limits, limited, pom_limits
from project_validator.ecosystems.jvm.mutation import gradle_thresholds, pom_thresholds
from project_validator.facts import Command, Fact, Facts, Origin, Setting, resolved
from project_validator.facts.audit import audited, auditor
from project_validator.facts.coverage import Granularity, coverage_tool, reported
from project_validator.facts.dependencies import Locked
from project_validator.facts.expansion import Action
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.settings import SettingsReader, matched_settings, settings, xml_element
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Claim, Run, defined_by, either, starts
from project_validator.tools.audits import multi_ecosystem_audits

# JUnit and TestNG annotate tests; Kotest specs extend a spec style.
JVM_TEST_FILES = TestFiles(
    name=(
        "@Test methods, JUnit 3 TestCase classes, Kotest specs or Spock specifications under src/test (or another "
        "test source set)"
    ),
    languages=JVM_LANGUAGES,
    # src/test/java (or groovy), a Kotlin multiplatform test source set, or a `test` directory a build names as its
    # test sources (`<testSourceDirectory>test</testSourceDirectory>`).
    path=re.compile(r"(?:^|/)(?:src/\w*[Tt]est/(?:java|kotlin|groovy)|test)/.+\.(?:java|kt|groovy)$"),
    contains=re.compile(
        r"@(?:org\.junit\.(?:jupiter\.api\.)?)?(?:Test|TestFactory|ParameterizedTest|RepeatedTest|TestTemplate)\b"
        r"|\bextends\s+(?:junit\.framework\.)?TestCase\b"
        r"|:\s*(?:Fun|String|Describe|Behavior|Should|Free|Word|Feature|Expect|Annotation)Spec\b"
        r"|\bextends\s+(?:spock\.lang\.)?Specification\b"
    ),
)


# The lifecycle phases and tasks that run the tests.
_TESTS = {
    "maven": frozenset({"test", "package", "verify", "install", "deploy"}),
    "gradle": frozenset({"test", "check", "build"}),
}


def _build_tests(command: Command, _facts: Facts) -> Run | None:
    found = build_steps(command)
    return tested() if found is not None and set(found[1]) & _TESTS[found[0]] else None


BUILD_TESTS = test_runner(
    name="mvn test or gradle test",
    languages=JVM_LANGUAGES,
    how="mvn test or gradle test",
    runs=_build_tests,
    tests=tests_of(JVM_TEST_FILES.name),
)


_PLUGIN_BLOCK = re.compile(r"<plugin>(.*?)</plugin>", re.DOTALL)


_ARTIFACT = re.compile(r"<artifactId>\s*([\w.-]+)\s*</artifactId>")


_GOAL = re.compile(r"<goal>\s*([\w.:-]+)\s*</goal>")


def _read_maven_plugins(path: str, text: str) -> Iterator[Setting]:
    """Each plugin a POM declares with its bound goals (`plugin.<artifactId>`); regex-matched if the POM won't parse."""
    try:
        root = xml_element(text)
    except ElementTree.ParseError:
        blocks = ((_ARTIFACT.search(block), _GOAL.findall(block)) for block in _PLUGIN_BLOCK.findall(text))
        found = ((f"plugin.{artifact[1]}", tuple(goals)) for artifact, goals in blocks if artifact)
        yield from settings("Maven", path, found, heuristic=True)
        return
    for plugin in root.iter("plugin"):
        artifact = (plugin.findtext("artifactId") or "").strip()
        goals = tuple((goal.text or "").strip() for goal in plugin.iter("goal"))
        yield from settings("Maven", path, ((f"plugin.{artifact}", goals),) if artifact else ())
        yield from pom_thresholds(path, plugin)
        yield from pom_limits(path, artifact, plugin)
    # The POM's artifact and its parent's, to spot an external parent that may declare plugins (`jvm.undeclared`).
    ids = (("artifact", root.findtext("artifactId")), ("parent", root.findtext("parent/artifactId")))
    yield from settings("Maven", path, ((key, value.strip()) for key, value in ids if value and value.strip()))


MAVEN_PLUGINS = SettingsReader(name="Maven", files=(POM,), read=_read_maven_plugins)


_GRADLE_PLUGIN_ID = re.compile(GRADLE_PLUGIN.format(r"([\w.-]+)"))


_GRADLE_TASK_LINK = re.compile(r"\b(?:finalizedBy|dependsOn)\b\s*\(?\s*(?:tasks\.(?:named\s*\(\s*)?)?[\"']?(\w+)")


def _read_gradle_settings(path: str, text: str) -> Iterator[Setting]:
    """The plugins a Gradle build applies and the tasks it links (`finalizedBy`), regex-matched; PIT's thresholds and
    JaCoCo's and Kover's coverage limits."""
    yield from matched_settings(
        "Gradle", path, text, {"plugin": (_GRADLE_PLUGIN_ID, None), "task": (_GRADLE_TASK_LINK, None)}
    )
    yield from gradle_thresholds(path, text)
    yield from gradle_limits(path, text)


# Every Gradle script: convention plugins under buildSrc apply plugins too.
GRADLE_SETTINGS = SettingsReader(name="Gradle", files=("*.gradle", "*.gradle.kts"), read=_read_gradle_settings)


def _jvm_coverage(report: Wiring, check: Wiring, tool: str) -> Claim:
    """A report measures lines and branches; a check (#919) gates what the build's limits of `tool` do, unknown if
    a switch that may turn it off is (#812)."""

    def checked(command: Command, facts: Facts) -> Run | None:
        (gated, ungated, unread), limits, unsettled = limited(tool, facts, resolved(command))
        run = plugin_run(
            check,
            lambda read: reported(
                Granularity.LINE,
                Granularity.BRANCH,
                gated=gated,
                read=(*read, *limits),
                ungated=ungated,
                unread=unread,
            ),
        )(command, facts)
        return run and replace(run, unsettled="; ".join(filter(None, [run.unsettled, unsettled])))

    return either(checked, plugin_run(report, lambda read: reported(Granularity.LINE, Granularity.BRANCH, read=read)))


# JaCoCo and Kover count branches; neither reports path coverage.
JACOCO = coverage_tool(
    name="JaCoCo",
    languages=JVM_LANGUAGES,
    can={
        Granularity.LINE: "jacoco:report or jacocoTestReport",
        Granularity.BRANCH: "jacoco:report or jacocoTestReport",
    },
    measures=_jvm_coverage(
        Wiring(
            report=re.compile(r"(?:org\.jacoco:)?jacoco(?:-maven-plugin)?(?::[^:]+)?:report[\w-]*|jacoco\w*Report"),
            maven_plugin="jacoco-maven-plugin",
            bound_goal=re.compile(r"report[\w-]*"),
        ),
        Wiring(
            report=re.compile(
                r"(?:org\.jacoco:)?jacoco(?:-maven-plugin)?(?::[^:]+)?:check|jacoco\w*CoverageVerification"
            ),
            maven_plugin="jacoco-maven-plugin",
            bound_goal=re.compile(r"check"),
        ),
        JACOCO_NAME,
    ),
    reads=("Maven", "Gradle"),
    gates={
        Granularity.LINE: "jacoco:check or jacocoTestCoverageVerification with a limit",
        Granularity.BRANCH: "jacoco:check or jacocoTestCoverageVerification with a BRANCH limit",
    },
)


KOVER = coverage_tool(
    name="Kover",
    languages=JVM_LANGUAGES,
    can={Granularity.LINE: "koverXmlReport", Granularity.BRANCH: "koverXmlReport"},
    measures=_jvm_coverage(
        Wiring(
            report=re.compile(
                r"kover\w*Report|(?:org\.jetbrains\.kotlinx:)?kover(?:-maven-plugin)?(?::[^:]+)?:report[\w-]*"
            ),
            maven_plugin="kover-maven-plugin",
            bound_goal=None,
            gradle_plugin="org.jetbrains.kotlinx.kover",
        ),
        # The Gradle plugin makes `check` run `koverVerify`.
        Wiring(
            report=re.compile(r"kover\w*Verify|(?:org\.jetbrains\.kotlinx:)?kover(?:-maven-plugin)?(?::[^:]+)?:verify"),
            maven_plugin="kover-maven-plugin",
            bound_goal=re.compile(r"verify"),
            gradle_plugin="org.jetbrains.kotlinx.kover",
        ),
        KOVER_NAME,
    ),
    reads=("Maven", "Gradle"),
    gates={
        Granularity.LINE: "koverVerify with a bound",
        Granularity.BRANCH: "koverVerify with a BRANCH bound",
    },
)


def _build_formatter(check: Wiring, apply: re.Pattern[str]) -> Claim:
    """A formatter run by Maven or Gradle: its check goal or task (direct or bound to verification), or its apply."""

    def formats(command: Command, facts: Facts) -> Run | None:
        read = wired_run(check, command, facts)
        if read is not None:
            run = formatted(command, facts, checks=True, read=read)
            return None if run is None else replace(run, inert=undeclared(check, command, facts))
        found = build_steps(command)
        applies = found is not None and any(map(apply.fullmatch, found[1]))
        return formatted(command, facts, checks=False) if applies else None

    return formats


# Every formatter here has built-in formatting rules (Spotless applies one of them).
SPOTLESS = format_tool(
    name="Spotless",
    languages=JVM_LANGUAGES,
    can={Enforcement.CHECK: "mvn spotless:check or gradle spotlessCheck", Enforcement.APPLY: "spotless:apply"},
    formats=_build_formatter(
        Wiring(
            report=re.compile(
                r"(?:com\.diffplug\.spotless:)?spotless(?:-maven-plugin)?(?::[^:]+)?:check|spotlessCheck"
            ),
            maven_plugin="spotless-maven-plugin",
            bound_goal=re.compile("check"),
            gradle_plugin="com.diffplug.spotless",
        ),
        apply=re.compile(r"(?:\S+:)?spotless(?:-maven-plugin)?(?::[^:]+)?:apply|spotlessApply"),
    ),
    style=plugin_definition("spotless-maven-plugin", "com.diffplug.spotless"),
    reads=("Maven", "Gradle"),
)


FMT_MAVEN_PLUGIN = format_tool(
    name="fmt-maven-plugin",
    languages=frozenset({JAVA}),
    can={Enforcement.CHECK: "mvn fmt:check", Enforcement.APPLY: "mvn fmt:format"},
    formats=_build_formatter(
        Wiring(
            report=re.compile(r"(?:com\.spotify\.fmt:)?fmt(?:-maven-plugin)?(?::[^:]+)?:check"),
            maven_plugin="fmt-maven-plugin",
            bound_goal=re.compile("check"),
        ),
        apply=re.compile(r"(?:com\.spotify\.fmt:)?fmt(?:-maven-plugin)?(?::[^:]+)?:format"),
    ),
    style=plugin_definition("fmt-maven-plugin"),
    reads=("Maven",),
)


# Spring Java Format: the Maven `validate` goal (often bound to the build) or Gradle's `checkFormat`, which `check`
# runs; `apply` rewrites the sources.
SPRING_JAVA_FORMAT = format_tool(
    name="Spring Java Format",
    languages=frozenset({JAVA}),
    # Recognised where a project uses it, never suggested: it is Spring's own formatting.
    can={Enforcement.CHECK: "", Enforcement.APPLY: ""},
    formats=_build_formatter(
        Wiring(
            report=re.compile(
                r"(?:io\.spring\.javaformat:)?spring-javaformat(?:-maven-plugin)?(?::[^:]+)?:validate|checkFormat"
            ),
            maven_plugin="spring-javaformat-maven-plugin",
            bound_goal=re.compile("validate"),
            gradle_plugin="io.spring.javaformat",
        ),
        apply=re.compile(r"(?:io\.spring\.javaformat:)?spring-javaformat(?:-maven-plugin)?(?::[^:]+)?:apply"),
    ),
    style=plugin_definition("spring-javaformat-maven-plugin", "io.spring.javaformat"),
    reads=("Maven", "Gradle"),
)


GOOGLE_JAVA_FORMAT = format_tool(
    name="google-java-format",
    languages=frozenset({JAVA}),
    can={
        Enforcement.CHECK: "google-java-format --set-exit-if-changed",
        Enforcement.APPLY: "google-java-format --replace",
    },
    formats=flagged(("google-java-format",), checks=("--set-exit-if-changed",), applies=("--replace", "-i", "-r")),
    style=defined_by(),
)


KTFMT = format_tool(
    name="ktfmt",
    languages=frozenset({KOTLIN}),
    can={Enforcement.CHECK: "ktfmt --set-exit-if-changed", Enforcement.APPLY: "ktfmt"},
    formats=flagged(("ktfmt",), checks=("--set-exit-if-changed",)),
    style=defined_by(),
)


KTLINT = format_tool(
    name="ktlint",
    languages=frozenset({KOTLIN}),
    can={Enforcement.CHECK: "ktlint or gradle ktlintCheck", Enforcement.APPLY: "ktlint --format"},
    formats=either(
        flagged(("ktlint",), applies=("-F", "--format")),
        _build_formatter(
            Wiring(
                report=re.compile(r"ktlint(?:-maven-plugin)?(?::[^:]+)?:check|ktlint\w*Check"),
                maven_plugin="ktlint-maven-plugin",
                bound_goal=re.compile("check"),
                gradle_plugin="org.jlleitschuh.gradle.ktlint",
            ),
            apply=re.compile(r"ktlint(?:-maven-plugin)?(?::[^:]+)?:format|ktlint\w*Format"),
        ),
    ),
    style=plugin_definition("ktlint-maven-plugin", "org.jlleitschuh.gradle.ktlint"),
    reads=("Maven", "Gradle"),
)


def _dependency_check(command: Command, facts: Facts) -> Run | None:
    """OWASP dependency-check: its goal or task, its plugin bound to verification, or its CLI."""
    if starts(("dependency-check",), ("dependency-check.sh",))(command):
        return audited()
    wiring = Wiring(
        report=re.compile(
            r"(?:org\.owasp:)?dependency-check(?:-maven)?(?::[^:]+)?:(?:check|aggregate)|dependencyCheck(?:Analyze|Aggregate)"
        ),
        maven_plugin="dependency-check-maven",
        bound_goal=re.compile("check|aggregate"),
    )  # the Gradle plugin adds no task to check, so applying it runs nothing
    return plugin_run(wiring, lambda read: audited(read=read))(command, facts)


AUDITORS = (
    auditor(
        name="OWASP dependency-check",
        languages=JVM_LANGUAGES,
        how="OWASP dependency-check (dependency-check:check, or gradle dependencyCheckAnalyze)",
        audits=_dependency_check,
        reads=("Maven", "Gradle"),
    ),
    *multi_ecosystem_audits(JVM_LANGUAGES),
)


DEPENDENCY_CHECK_ACTION = Action(
    name="dependency-check/Dependency-Check_Action", runs=lambda _inputs: (("dependency-check",),)
)


MAVEN_CONFIG = ".mvn/maven.config"


def _read_maven_config(path: str, text: str) -> Iterator[Fact]:
    """Maven's own options: with --strict-checksums, it fails on a dependency whose checksum does not match."""
    if STRICT_CHECKSUMS & set(text.split()):
        yield Locked(origin=Origin(path=path), manager="Maven")


MAVEN_STRICT_CHECKSUMS = SettingsReader(name="Maven options", files=(MAVEN_CONFIG,), read=_read_maven_config)
