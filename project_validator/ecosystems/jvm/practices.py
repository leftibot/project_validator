"""The JVM's practices: the compiler settings asked for, and their wording."""

from __future__ import annotations

import re
from collections.abc import Iterator
from fnmatch import fnmatchcase

from project_validator import policy_tables
from project_validator.ecosystems.jvm import JAVA, KOTLIN, POM, build_steps
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import program
from project_validator.facts.practices import (
    Evidence,
    Practice,
    PracticeName,
    Requirement,
    Wording,
    always,
    ci_texts,
    required,
    requirement_reader,
)
from project_validator.text import Pattern


def _setting(name: str, regex: str) -> Pattern:
    return Pattern(name, re.compile(regex, re.IGNORECASE | re.DOTALL))


# javac's core is -Xlint, the recommended warnings; -Xlint:all is the rest (#871). One named (-Xlint:unchecked) is
# neither.
XLINT = _setting("-Xlint", r"-Xlint(?::all)?(?![:\w-])")
XLINT_ALL = _setting("-Xlint:all", r"-Xlint:all(?![\w-])")


# What lowers kotlinc's default warnings, which are its core (#871): `suppressWarnings`, `-nowarn`, or the Maven
# plugin's `<nowarn>`.
KOTLIN_LOWERED = _setting(
    "Kotlin warnings lowered",
    r"\bsuppressWarnings\b\s*(?:=|\.set\s*\()\s*true\b|<nowarn>\s*true\s*</nowarn>|[\"'>]-nowarn\b",
)


# maven-compiler-plugin's `failOnWarning` (upstream #487); maven-dependency-plugin's is not about javac warnings.
_FAIL_ON_WARNING = r"<artifactId>maven-compiler-plugin</artifactId>(?:(?!</plugin>).)*?<failOnWarning>\s*true\s*<"

_JVM_WARNINGS_AS_ERRORS = (
    required(_setting("-Werror", r"-Werror\b")),
    required(_setting("failOnWarning", _FAIL_ON_WARNING)),
    required(_setting("allWarningsAsErrors", r"\ballWarningsAsErrors\b(?:\s*(?:=|\.set\s*\()\s*|>\s*)true\b")),
)


# Every Gradle script, since convention plugins (e.g. under `buildSrc/`) set compiler options for other projects.
JVM_WARNING_SETTINGS = requirement_reader(
    "JVM warning settings",
    (POM, "*.gradle", "*.gradle.kts"),
    (required(XLINT), required(XLINT_ALL), required(KOTLIN_LOWERED), *_JVM_WARNINGS_AS_ERRORS),
)


_COMPILING = policy_tables.load("warning_cores")["kotlin"]
# A CI command that may compile Kotlin, searched for its steps.
_BUILDS = re.compile(r"\b(?:gradlew?|mvnw?|kotlinc)\b")


def _compiles_kotlin(command: Command) -> bool:
    """Whether a CI command compiles Kotlin: kotlinc, or a Gradle task or Maven phase that compiles."""
    if program(resolved(command)) == "kotlinc":
        return True
    found = build_steps(command)
    if found is None:
        return False
    kind, steps = found
    if kind == "maven":
        return any(step in _COMPILING["maven_phases"] for step in steps)
    return any(fnmatchcase(step, task) for step in steps for task in _COMPILING["gradle_tasks"])


def _kotlin_lowering(facts: Facts) -> Iterator[str]:
    """The files lowering kotlinc's defaults, named where the core is missing."""
    found = facts.settings(JVM_WARNING_SETTINGS.name)
    return (setting.path for setting in found if setting.key == KOTLIN_LOWERED.name)


def _kotlin_defaults(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    """kotlinc's default warnings (the core, docs/rules.md section 2): CI compiles Kotlin, and no setting lowers them
    (#871). The JVM builds are judged whole."""
    matched = ci_texts(facts).matching(_BUILDS)  # pragma: no mutate (hints narrow the search only)
    compiles = any(isinstance(found, Command) and _compiles_kotlin(found) for found in matched)
    if compiles and not any(_kotlin_lowering(facts)):
        yield Evidence("CI")


_KOTLIN_DEFAULTS = Requirement(
    name="Kotlin's default warnings", found=_kotlin_defaults, lacking=_kotlin_lowering, lowers=True
)


JAVA_WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=frozenset({JAVA}),
    requirements=always(required(XLINT), required(XLINT_ALL)),
    reads=(JVM_WARNING_SETTINGS.name,),
    words=Wording(
        kind="JVM compiler warnings",
        hint="add -Xlint:all to javac's compilerArgs",
    ),
)


KOTLIN_WARNINGS_PRACTICE = Practice(
    name=PracticeName.WARNINGS,
    languages=frozenset({KOTLIN}),
    requirements=always(_KOTLIN_DEFAULTS),
    reads=(JVM_WARNING_SETTINGS.name,),
    words=Wording(
        kind="JVM compiler warnings",
        hint="compile Kotlin in CI (Gradle or Maven), keeping its default warnings (no suppressWarnings or -nowarn)",
    ),
)


# javac and kotlinc only: groovyc cannot make warnings errors.
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=frozenset({JAVA, KOTLIN}),
    requirements=always(*_JVM_WARNINGS_AS_ERRORS),
    any_one=True,
    reads=(JVM_WARNING_SETTINGS.name,),
    words=Wording(
        kind="warnings as errors",
        searched="the Maven or Gradle build, or CI configuration",
        hint="set maven-compiler-plugin's <failOnWarning>true</failOnWarning>, or add -Werror to javac's compilerArgs "
        "(Kotlin: allWarningsAsErrors = true)",
    ),
)
