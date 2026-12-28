"""Java and Kotlin on the JVM: built with Maven or Gradle, judged by the JDK versions CI runs.

Build plugins wire tools into the build (a Maven goal bound to `verify`, a Gradle task added to `check`), so build
files count as CI configuration when CI runs the build that far.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from project_validator.core import Context
from project_validator.ecosystems.model import BuildSystem, Ecosystem, input_named, setting_pattern, toolchain_patterns
from project_validator.facts import Command, Facts, Origin, Setting, resolved
from project_validator.facts.arguments import option_values, positional, program
from project_validator.facts.axes import versions_axis
from project_validator.facts.dependencies import PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import CommandExpander, Expansion, Invocation, joined
from project_validator.facts.outputs import BuildOutput, directory_output, ignored_at_top_level
from project_validator.facts.tools import Claim, Definition, Run

JAVA = "Java"


KOTLIN = "Kotlin"


# Groovy is most often tests (Spock).
GROOVY = "Groovy"


JVM_LANGUAGES = frozenset({JAVA, KOTLIN, GROOVY})


POM = "pom.xml"


GRADLE_BUILD_FILES = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")


def _output_beside(name: str, build_files: tuple[str, ...]) -> Callable[[Path], bool]:
    def is_build_tree(directory: Path) -> bool:
        return directory.name == name and any((directory.parent / build_file).is_file() for build_file in build_files)

    return is_build_tree


def _build_outputs(build_system: str, directory: str, *more: str) -> BuildOutput:
    languages, systems = JVM_LANGUAGES, frozenset({build_system})
    return directory_output(
        directory, languages=languages, build_systems=systems, also=more, artifacts=(*more, "*.class")
    )


MAVEN_TARGET = _build_outputs("Maven", "target")


GRADLE_BUILD = _build_outputs("Gradle", "build", ".gradle/")


MAVEN = BuildSystem(
    name="Maven",
    files=(POM,),
    is_build_tree=_output_beside("target", (POM,)),
)


GRADLE = BuildSystem(
    name="Gradle",
    files=GRADLE_BUILD_FILES,
    is_build_tree=_output_beside("build", GRADLE_BUILD_FILES),
)


# Maven and Gradle commands, and the phases or tasks that compile.
MAVEN_COMMAND = r"(?<![\w-])(?:\./)?mvnw?(?:\.cmd)?\b"


GRADLE_COMMAND = r"(?<![\w-])(?:\./)?gradlew?(?:\.bat)?\b"


MVN = rf"{MAVEN_COMMAND}[^\n]*"


GRADLE_RUN = rf"{GRADLE_COMMAND}[^\n]*"


RUNS_BUILD = re.compile(
    rf"{MVN}\b(?:compile|test|package|verify|install|deploy)\b"
    rf"|{GRADLE_RUN}\b(?:build|check|test|assemble|classes|compile\w*)\b"
)


GRADLE_PLUGIN = r"""(?:id\s*\(?\s*|apply\s+plugin:\s*|plugins\.apply\s*\(\s*)["']{}["']"""


SOURCE_SUFFIXES = (".java", ".kt")


# mvn and gradle options that take a value, so values are not taken for goals or tasks.
_MAVEN_VALUES = frozenset(
    {
        "-f",
        "--file",
        "-s",
        "--settings",
        "-gs",
        "-P",
        "--activate-profiles",
        "-pl",
        "--projects",
        "-T",
        "--threads",
        "-rf",
        "--resume-from",
        "-l",
        "--log-file",
    }
)


_GRADLE_VALUES = frozenset(
    {
        "-x",
        "--exclude-task",
        "-p",
        "--project-dir",
        "-c",
        "-I",
        "--init-script",
        "--max-workers",
        "-g",
        "--gradle-user-home",
    }
)


def build_steps(command: Command) -> tuple[str, list[str]] | None:
    """For a Maven or Gradle command, its kind and the goals, phases or tasks it runs."""
    argv = resolved(command)
    name = program(argv)
    if name in ("mvn", "mvnw"):
        return "maven", positional(argv, _MAVEN_VALUES)[0]
    if name in ("gradle", "gradlew"):
        return "gradle", [step.rsplit(":", 1)[-1] for step in positional(argv, _GRADLE_VALUES)[0]]
    return None


# A bare `mvn` runs the POM's `<defaultGoal>`.
_DEFAULT_GOAL = re.compile(r"<defaultGoal>\s*([^<]+?)\s*</defaultGoal>")


def _maven_default_goal(command: Command, context: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if program(argv) not in ("mvn", "mvnw") or positional(argv, _MAVEN_VALUES)[0]:
        return None
    named = option_values(argv, "-f", "--file")
    pom = joined(command.directory, named[0] if named else "pom.xml")
    if not context.project.exists(pom) or (found := _DEFAULT_GOAL.search(context.project.read_text(pom))) is None:
        return None
    goals = found[1].split()
    return [Invocation(argv=(*argv, *goals), line=f"{pom}'s defaultGoal", origin=Origin(path=pom, at=("defaultGoal",)))]


MAVEN_DEFAULT_GOAL = CommandExpander(name="Maven's default goal", expand=_maven_default_goal)
# A bare `gradle` or `./gradlew` runs the build script's `defaultTasks` (`defaultTasks("build")` or
# `defaultTasks 'build'`); with none, `help`, which builds nothing (#966).
_DEFAULT_TASKS = re.compile(r"^\s*defaultTasks\b\s*(?:\(([^)]*)\)|([^\n]*))", re.MULTILINE)
_QUOTED = re.compile(r"""["']([^"'\s]+)["']""")


def _gradle_default_tasks(command: Command, context: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if program(argv) not in ("gradle", "gradlew") or positional(argv, _GRADLE_VALUES)[0]:
        return None
    folder = joined(command.directory, next(iter(option_values(argv, "-p", "--project-dir")), "."))
    for name in ("build.gradle.kts", "build.gradle"):
        script = joined(folder, name)
        if context.project.exists(script) and (found := _DEFAULT_TASKS.search(context.project.read_text(script))):
            tasks = tuple(_QUOTED.findall(found[1] if found[1] is not None else found[2]))
            origin = Origin(path=script, at=("defaultTasks",))
            return [Invocation(argv=(*argv, *tasks), line=f"{script}'s defaultTasks", origin=origin)] if tasks else None
    return None


GRADLE_DEFAULT_TASKS = CommandExpander(name="Gradle's default tasks", expand=_gradle_default_tasks)


def _verifies(kind: str, steps: list[str]) -> bool:
    """Whether the build reaches Maven's verify phase or Gradle's check task."""
    return bool(set(steps) & ({"verify", "install", "deploy"} if kind == "maven" else {"build", "check"}))


@dataclass(frozen=True, slots=True, kw_only=True)
class Wiring:
    """How a JVM tool runs: directly by a goal or task (`report`), or through a Maven plugin (bound to `bound_goal`
    if given), Gradle plugin or linked task during verification."""

    report: re.Pattern[str]
    maven_plugin: str
    bound_goal: re.Pattern[str] | None
    gradle_plugin: str | None = None
    # Whether Maven finds the plugin by prefix undeclared; `maven-*-plugin` always are, this marks others (codehaus).
    found_by_prefix: bool = False

    @property
    def maven_s_own(self) -> bool:
        return self.found_by_prefix or self.maven_plugin.startswith("maven-")


def _wired(wiring: Wiring, kind: str, facts: Facts) -> list[Setting]:
    if kind == "maven":
        plugins = facts.where(Setting, tool="Maven", key=f"plugin.{wiring.maven_plugin}")
        goal = wiring.bound_goal
        # A Maven plugin setting's value is a tuple of goal names.
        return [found for found in plugins if goal is None or any(map(goal.fullmatch, found.value))]  # type: ignore[call-overload]
    applied = [
        found for found in facts.where(Setting, tool="Gradle", key="plugin") if found.value == wiring.gradle_plugin
    ]
    linked = [
        found for found in facts.where(Setting, tool="Gradle", key="task") if wiring.report.fullmatch(str(found.value))
    ]
    return [*applied, *linked]


def wired_run(wiring: Wiring, command: Command, facts: Facts) -> tuple[Setting, ...] | None:
    """The settings read if a command runs the wiring's tool: () when run directly, the wiring settings when through
    verification; None when not run."""
    found = build_steps(command)
    if found is None:
        return None
    kind, steps = found
    if any(wiring.report.fullmatch(step) for step in steps):
        return ()
    if _verifies(kind, steps) and (read := _wired(wiring, kind, facts)):
        return tuple(read)
    return None


def undeclared(wiring: Wiring, command: Command, facts: Facts) -> str:
    """Why a prefixed goal (`jacoco:report`) fails: no POM declares the plugin (upstream #476); "" if it runs or may.

    Full names and plugins Maven finds itself need no declaration; an external parent POM may declare it.
    """
    found = build_steps(command)
    if found is None or found[0] != "maven" or wiring.maven_s_own:
        return ""
    goals = [step for step in found[1] if wiring.report.fullmatch(step) and step.count(":") == 1]
    if not goals or facts.where(Setting, tool="Maven", key=f"plugin.{wiring.maven_plugin}"):
        return ""
    artifacts = {str(setting.value) for setting in facts.where(Setting, tool="Maven", key="artifact")}
    if any(str(setting.value) not in artifacts for setting in facts.where(Setting, tool="Maven", key="parent")):
        return ""
    return f"no POM declares {wiring.maven_plugin}, so Maven finds no plugin for {goals[0]}"


def plugin_run(wiring: Wiring, made: Callable[[tuple[Setting, ...]], Run]) -> Claim:
    """Claims a command running the wiring's tool (see `wired_run`), inert if it cannot run (see `undeclared`)."""

    def claims(command: Command, facts: Facts) -> Run | None:
        read = wired_run(wiring, command, facts)
        if read is None:
            return None
        return replace(made(read), inert=undeclared(wiring, command, facts))

    return claims


def plugin_definition(maven_plugin: str, gradle_plugin: str | None = None) -> Definition:
    """A plugin-run tool is defined where the build declares the plugin."""

    def found(facts: Facts) -> Iterator[str]:
        yield from (setting.path for setting in facts.where(Setting, tool="Maven", key=f"plugin.{maven_plugin}"))
        gradle = (setting for setting in facts.where(Setting, tool="Gradle", key="plugin"))
        yield from (setting.path for setting in gradle if setting.value == gradle_plugin)

    return Definition(found=found)


MAVEN_DEPENDENCY = re.compile(r"<dependency>")


GRADLE_DEPENDENCY = re.compile(r"^\s*(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\b", re.MULTILINE)


GRADLE_LOCKS = ("gradle/verification-metadata.xml", "gradle.lockfile")


STRICT_CHECKSUMS = frozenset({"--strict-checksums", "-C"})


MAVEN_DEPENDENCIES = manifest_reader(
    name="Maven dependencies",
    manager="Maven",
    files=(POM,),
    declares=lambda _path, text: bool(MAVEN_DEPENDENCY.search(text)),
)


GRADLE_DEPENDENCIES = manifest_reader(
    name="Gradle dependencies",
    manager="Gradle",
    files=("build.gradle", "build.gradle.kts"),
    declares=lambda _path, text: bool(GRADLE_DEPENDENCY.search(text)),
)


GRADLE_LOCKFILES = lockfile_reader(manager="Gradle", files=GRADLE_LOCKS)


def _maven_verifies(command: Command) -> bool:
    argv = resolved(command)
    return program(argv) in {"mvn", "mvnw"} and bool(STRICT_CHECKSUMS & set(argv))


MAVEN_PACKAGES = PackageManager(
    name="Maven",
    languages=JVM_LANGUAGES,
    lock_hint="verify them: run Maven with --strict-checksums (in .mvn/maven.config)",
    verified_by=_maven_verifies,
)


GRADLE_PACKAGES = PackageManager(
    name="Gradle",
    languages=JVM_LANGUAGES,
    lock_hint="verify them: commit gradle/verification-metadata.xml (gradle --write-verification-metadata sha256) "
    "or a gradle.lockfile",
)


CLASS_FILES = BuildOutput(
    languages=JVM_LANGUAGES,
    name="compiled classes",
    globs=ignored_at_top_level(r"\*\.class"),
    paths=("App.class",),
    hint="consider ignoring *.class",
    artifacts=("*.class",),
    # Inside Maven's target/ and Gradle's build/, which are outputs of their own.
    contained_by=frozenset({"Maven", "Gradle"}),
)


_JDK = r"(\d+(?:\.\d+)*)"


JDK_VERSIONS = (
    re.compile(setting_pattern("java-version", _JDK)),
    # coursier/setup-action's `jvm` input: `jvm: 21`, `jvm: temurin:21`.
    re.compile(rf"\bjvm:\s*(?:[\w-]+:)?{_JDK}\b"),
    re.compile(rf"\b(?:eclipse-temurin|openjdk|amazoncorretto|sapmachine|azul/zulu-openjdk\w*):{_JDK}"),
    re.compile(rf"\bmaven:[\d.]+-[a-z-]+?-{_JDK}\b"),
    re.compile(rf"\bgradle:[\w.-]*?jdk-?{_JDK}\b"),
)


# A test JDK chosen by a toolchain property (`-Ptest.java.version=11`, `-Dsurefire.toolchain.version=11`).
TEST_JDK = re.compile(
    r"(?<!\S)-[PD](?=[\w.-]*(?:test|toolchain))(?=[\w.-]*(?:java|jdk|toolchain))[\w.-]+=[\"']?(\d+)\b"
)


JVM = Ecosystem(
    label="JVM",
    links={
        "JVM": "https://en.wikipedia.org/wiki/Java_virtual_machine",
        "Groovy": "https://groovy-lang.org/",
        "Java": "https://dev.java/",
        "Kotlin": "https://kotlinlang.org/",
    },
    languages=JVM_LANGUAGES,
    build_systems=(MAVEN, GRADLE),
    source_suffixes={".java": JAVA, ".kt": KOTLIN, ".groovy": GROOVY},
    # Kotlin scripts and `.gradle` files are mostly Gradle builds, with no language.
    ambiguous_suffixes={".kts": None, ".gradle": None},
    toolchain=replace(
        toolchain_patterns(
            "JDK",
            more=JDK_VERSIONS,
            programs=("mvn", "mvnw", "gradle", "gradlew", "javac"),
            setup=("java",),
            steps=(("actions/setup-java", input_named("java-version")),),
        ),
        chosen_by=(TEST_JDK,),
    ),
)


JDK_AXIS = versions_axis("JDK version", "JDK", JVM_LANGUAGES)
