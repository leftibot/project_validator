"""The JVM profile's rules, judged by the generic checks in the Maven and Gradle project layouts."""

from __future__ import annotations

import re
import unittest
from dataclasses import replace

from project_validator.core import Check, Options, Result, Status
from project_validator.ecosystems.jvm import GRADLE_PACKAGES, JVM, MAVEN_PACKAGES, Wiring, coverage_limits
from project_validator.ecosystems.jvm.tools import _jvm_coverage
from project_validator.facts import Command, Facts, Setting, Unknown
from project_validator.facts.coverage import Granularity, reported
from project_validator.facts.settings import settings, xml_root
from project_validator.facts.tools import Run, ToolRun
from project_validator.questions.practices import warning_answers
from tests.support import (
    GITHUB_WORKFLOW,
    checks_named,
    ci,
    make_context,
    run_as,
    run_in_layout,
    said,
    temp_project,
)

(
    CODE_FORMATTING,
    COMMITTED_ARTIFACTS,
    COMPILER_WARNINGS,
    COVERAGE,
    DEPENDENCY_AUDIT,
    DEPENDENCY_MANAGEMENT,
    FUNCTION_LIMITS,
    PLATFORM_MATRIX,
    SECURITY_SCANNING,
    STATIC_ANALYSIS,
    TESTS_RUN,
    VCS_IGNORE,
    WARNINGS_AS_ERRORS,
) = checks_named(
    "code-formatting",
    "committed-artifacts",
    "compiler-warnings",
    "coverage",
    "dependency-audit",
    "dependency-management",
    "function-limits",
    "platform-matrix",
    "security-scanning",
    "static-analysis",
    "tests-run",
    "vcs-ignore",
    "warnings-as-errors",
)
MAVEN_VERIFY = "./mvnw -B verify"
GRADLE_CHECK = "./gradlew check"


def _pom(plugins: str = "", dependencies: str = "") -> dict[str, str]:
    return {
        "pom.xml": f"<project><dependencies>{dependencies}</dependencies>"
        f"<build><plugins>{plugins}</plugins></build></project>\n"
    }


def _plugin(artifact: str, *goals: str) -> str:
    bound = "".join(f"<goal>{goal}</goal>" for goal in goals)
    executions = f"<executions><execution><goals>{bound}</goals></execution></executions>"
    return f"<plugin><artifactId>{artifact}</artifactId>{executions}</plugin>"


def _jacoco_check(limits: str, configured: str = "") -> dict[str, str]:
    """A POM binding JaCoCo's agent and check with `limits` (and `configured`), verified in CI."""
    rules = f"<configuration>{configured}<rules><rule><limits>{limits}</limits></rule></rules></configuration>"
    goals = "<goal>prepare-agent</goal><goal>check</goal>"
    plugin = f"<plugin><artifactId>jacoco-maven-plugin</artifactId><executions><execution><goals>{goals}</goals>{rules}"
    return {**_pom(f"{plugin}</execution></executions></plugin>"), **ci(MAVEN_VERIFY)}


def _gradle(build: str) -> dict[str, str]:
    return {"build.gradle.kts": build}


def _maven(test: unittest.TestCase, selected: Check, files: dict[str, str]) -> Result:
    return run_in_layout(test, "Maven Java", selected, files)


def _gradle_java(_test: unittest.TestCase, selected: Check, files: dict[str, str]) -> Result:
    with temp_project({"src/main/java/App.java": "class App {}\n", **files}) as root:
        return selected.run(make_context(root))


def _gradle_kotlin(test: unittest.TestCase, selected: Check, files: dict[str, str]) -> Result:
    return run_in_layout(test, "Gradle Kotlin", selected, files)


_GATED, _LINES_ONLY, _NOT_GATED = (
    (Status.PASS, "branch coverage is gated with {}"),
    (Status.WARN, "branch coverage is reported with {}; line coverage is enforced, but no branch threshold"),
    (Status.FAIL, "branch coverage is reported with {}, but no threshold fails CI when it falls"),
)
_UNREAD = (
    Status.UNKNOWN,
    "branch coverage is reported with {}, but whether a branch threshold fails CI is unknown: "
    "some of what it runs could not be read",
)
_JACOCO_LIMIT = "<limit><counter>{}</counter><minimum>0.80</minimum></limit>"
_KOVER = 'plugins { id("org.jetbrains.kotlinx.kover") version "0.9.0" }\nkover { reports { verify { rule { %s } } } }'
_VERIFICATION = "tasks.jacocoTestCoverageVerification { violationRules { rule { limit { %s } } } }"
# JaCoCo and Kover checks: files, the tool, and the coverage check's status and message (#919).
COVERAGE_CHECKS = {
    "Maven check, branches": (_jacoco_check(_JACOCO_LIMIT.format("BRANCH")), "JaCoCo", _GATED),
    "Maven check, lines": (_jacoco_check(_JACOCO_LIMIT.format("LINE")), "JaCoCo", _LINES_ONLY),
    "Maven check, instructions by default": (
        _jacoco_check("<limit><minimum>0.8</minimum></limit>"),
        "JaCoCo",
        _LINES_ONLY,
    ),
    "Maven check, missed at most": (
        _jacoco_check("<limit><counter>BRANCH</counter><value>MISSEDCOUNT</value><maximum>0</maximum></limit>"),
        "JaCoCo",
        _GATED,
    ),
    "Maven check, no limit": (_jacoco_check(""), "JaCoCo", _NOT_GATED),
    # A limit that is no number is not known (#812), in a POM or a Gradle script.
    "Maven check, not a number": (
        _jacoco_check("<limit><counter>BRANCH</counter><minimum>${coverage.min}</minimum></limit>"),
        "JaCoCo",
        _UNREAD,
    ),
    "Gradle verification, a computed maximum": (
        {
            **_gradle(_VERIFICATION % 'counter = "BRANCH"; value = "MISSEDCOUNT"; maximum = project.max * 2'),
            **ci("./gradlew test jacocoTestCoverageVerification"),
        },
        "JaCoCo",
        _UNREAD,
    ),
    "Gradle verification": (
        {
            **_gradle(_VERIFICATION % 'counter = "BRANCH"; minimum = "0.8".toBigDecimal()'),
            **ci("./gradlew test jacocoTestCoverageVerification"),
        },
        "JaCoCo",
        _GATED,
    ),
    "Kover, branches": (
        {**_gradle(_KOVER % "minBound(80, CoverageUnit.BRANCH)"), **ci(GRADLE_CHECK)},
        "Kover",
        _GATED,
    ),
    "Kover, a bound on lines": (
        {**_gradle(_KOVER % "bound { minValue = 80 }"), **ci("./gradlew koverVerify")},
        "Kover",
        _LINES_ONLY,
    ),
    "Kover, a bound on branches": (
        {**_gradle(_KOVER % "bound { minValue = 80; coverageUnits = CoverageUnit.BRANCH }"), **ci(GRADLE_CHECK)},
        "Kover",
        _GATED,
    ),
    # JaCoCo's limits are not Kover's.
    "Kover, with JaCoCo's limit": (
        {**_gradle(_KOVER % "" + _VERIFICATION % 'counter = "BRANCH"; minimum = 0.8'), **ci("./gradlew koverVerify")},
        "Kover",
        _NOT_GATED,
    ),
    "Kover at 0": ({**_gradle(_KOVER % "minBound(0)"), **ci(GRADLE_CHECK)}, "Kover", _NOT_GATED),
    "Kover's Maven plugin": (
        {
            **_pom(
                "<plugin><artifactId>kover-maven-plugin</artifactId><executions><execution><goals>"
                "<goal>instrumentation</goal><goal>verify</goal></goals></execution></executions><configuration>"
                "<rules><rule><bounds><bound><coverageUnits>BRANCH</coverageUnits><minValue>80</minValue>"
                "</bound></bounds></rule></rules></configuration></plugin>"
            ),
            **ci(MAVEN_VERIFY),
        },
        "Kover",
        _GATED,
    ),
}


_LINE, _BRANCH = Granularity.LINE, Granularity.BRANCH
_VERIFY, _REPORT = "./gradlew test jacocoTestCoverageVerification", "./gradlew test jacocoTestReport"
_GRADLE = ("build.gradle.kts",)


def _verified(limit: str, step: str = _VERIFY) -> dict[str, str]:
    return {**_gradle(_VERIFICATION % f'counter = "BRANCH"; {limit}'), **ci(step)}


# `_jvm_coverage` cases: the files, the run it claims, and what it reads (#919, #812).
_CLAIM_CASES = {
    "branches": (_verified("minimum = 0.8"), reported(_LINE, _BRANCH, gated=(_BRANCH,)), _GRADLE),
    "at 0": (_verified("minimum = 0"), reported(_LINE, _BRANCH, ungated="limit.BRANCH: 0"), _GRADLE),
    "not a number": (
        _verified("minimum = project.min"),
        reported(_LINE, _BRANCH, unread="limit.BRANCH: project.min"),
        _GRADLE,
    ),
    "a report": (_verified("minimum = 0.8", _REPORT), reported(_LINE, _BRANCH), ()),
    "Maven check": (
        _jacoco_check(_JACOCO_LIMIT.format("BRANCH")),
        reported(_LINE, _BRANCH, gated=(_BRANCH,)),
        ("pom.xml",),
    ),
    "Maven, -D skip": (
        {**_jacoco_check(_JACOCO_LIMIT.format("BRANCH")), **ci(f"{MAVEN_VERIFY} -Djacoco.skip")},
        reported(_LINE, _BRANCH, ungated="-Djacoco.skip"),
        ("pom.xml",),
    ),
    "Maven, skip unknown": (
        _jacoco_check(_JACOCO_LIMIT.format("BRANCH"), "<skip>${s}</skip>"),
        replace(
            reported(_LINE, _BRANCH, gated=(_BRANCH,)),
            unsettled="whether the coverage check fails the build: skip: ${s}, not true or false",
        ),
        ("pom.xml",),
    ),
    "Maven, limit and skip unknown": (
        _jacoco_check("<limit><counter>BRANCH</counter><minimum>${m}</minimum></limit>", "<skip>${s}</skip>"),
        replace(
            reported(_LINE, _BRANCH),
            unsettled="whether a threshold fails CI: limit.BRANCH: ${m}, not a number; "
            "whether the coverage check fails the build: skip: ${s}, not true or false",
        ),
        ("pom.xml",),
    ),
    "Maven report": (
        {**_pom(_plugin("jacoco-maven-plugin", "prepare-agent", "report")), **ci(MAVEN_VERIFY)},
        reported(_LINE, _BRANCH),
        ("pom.xml",),
    ),
}


class RecognitionTests(unittest.TestCase):
    def _structure(self, files: dict[str, str]) -> tuple[frozenset[str], tuple[tuple[str, int], ...]]:
        with temp_project(files) as root:
            structure = make_context(root).structure
            return structure.languages, structure.unrecognised_suffixes

    def test_kotlin_and_groovy_scripts_add_no_language(self) -> None:
        files = {"build.gradle.kts": "", "gradle/publish.gradle": "", "src/main/java/App.java": "", "x.kts": ""}
        self.assertEqual(self._structure(files), (frozenset({"Java"}), ()))

    def test_build_output_beside_a_build_file_is_not_inspected(self) -> None:
        files = {"pom.xml": "", "target/generated/App.kt": "", "lib/build.gradle": "", "lib/build/Gen.kt": ""}
        self.assertEqual(self._structure(files)[0], frozenset())


_OFF_BRANCH = _JACOCO_LIMIT.format("BRANCH")
_OFF_LIMIT = 'limit { counter = "BRANCH"; minimum = 0.8 }'
_OFF_VERIFICATION = "tasks.jacocoTestCoverageVerification { violationRules { %s } }"
_OFF_VERIFY = ci("./gradlew test jacocoTestCoverageVerification")
_UNKNOWN_SWITCH = "whether the coverage check fails the build: {}, not true or false"
_UNKNOWN_SWITCHES = {
    "Maven skip": (_jacoco_check(_OFF_BRANCH, "<skip>${skipCoverage}</skip>"), "skip: ${skipCoverage}"),
    "-D property": (
        {**_jacoco_check(_OFF_BRANCH), **ci(f"{MAVEN_VERIFY} -Djacoco.skip=$SKIP")},
        "-Djacoco.skip=$SKIP",
    ),
    "Gradle": (
        {**_gradle(_OFF_VERIFICATION % f"isFailOnViolation = strict\nrule {{ {_OFF_LIMIT} }}"), **_OFF_VERIFY},
        "isFailOnViolation = strict",
    ),
    "Gradle set": (
        {**_gradle(_OFF_VERIFICATION % f"failOnViolation.set(strict)\nrule {{ {_OFF_LIMIT} }}"), **_OFF_VERIFY},
        "failOnViolation.set(strict)",
    ),
    "rule": (
        {
            **_gradle(_OFF_VERIFICATION % f'rule {{ isEnabled = project.hasProperty("strict")\n{_OFF_LIMIT} }}'),
            **_OFF_VERIFY,
        },
        'isEnabled = project.hasProperty("strict")',
    ),
}
_SWITCHED_ON = {
    "Maven": _jacoco_check(_OFF_BRANCH, "<skip>false</skip><haltOnFailure>true</haltOnFailure>"),
    "-D": {**_jacoco_check(_OFF_BRANCH), **ci(f"{MAVEN_VERIFY} -Djacoco.skip=false")},
    "Gradle": {
        **_gradle(_OFF_VERIFICATION % f"isFailOnViolation = true\nrule {{ isEnabled = true; {_OFF_LIMIT} }}"),
        **_OFF_VERIFY,
    },
}

_SWITCHED_OFF = {
    "haltOnFailure": (_jacoco_check(_OFF_BRANCH, "<haltOnFailure>false</haltOnFailure>"), "haltOnFailure: false"),
    "skip": (_jacoco_check(_OFF_BRANCH, "<skip>true</skip>"), "skip: true"),
    "-Djacoco.skip": (
        {**_jacoco_check(_OFF_BRANCH), **ci(f"{MAVEN_VERIFY} -Djacoco.skip=true")},
        "-Djacoco.skip=true",
    ),
    "-Djacoco.haltOnFailure": (
        {**_jacoco_check(_OFF_BRANCH), **ci(f"{MAVEN_VERIFY} -Djacoco.haltOnFailure=false")},
        "-Djacoco.haltOnFailure=false",
    ),
    "isFailOnViolation": (
        {**_gradle(_OFF_VERIFICATION % f"isFailOnViolation = false\nrule {{ {_OFF_LIMIT} }}"), **_OFF_VERIFY},
        "isFailOnViolation = false",
    ),
    "failOnViolation": (
        {**_gradle(_OFF_VERIFICATION % f"failOnViolation = false\nrule {{ {_OFF_LIMIT} }}"), **_OFF_VERIFY},
        "failOnViolation = false",
    ),
    "rule isEnabled": (
        {**_gradle(_OFF_VERIFICATION % f"rule {{ isEnabled = false; {_OFF_LIMIT} }}"), **_OFF_VERIFY},
        "",
    ),
    "rule enabled": ({**_gradle(_OFF_VERIFICATION % f"rule {{ enabled = false\n{_OFF_LIMIT} }}"), **_OFF_VERIFY}, ""),
    "Kover rule disabled": (
        {**_gradle(_KOVER % "disabled = true; minBound(80, CoverageUnit.BRANCH)"), **ci(GRADLE_CHECK)},
        "",
    ),
    "Kover warning": (
        {
            **_gradle(
                'plugins { id("org.jetbrains.kotlinx.kover") version "0.9.0" }\n'
                "kover { reports { _OFF_VERIFY { warningInsteadOfFailure = true\n"
                "rule { minBound(80, CoverageUnit.BRANCH) } } } }"
            ),
            **ci(GRADLE_CHECK),
        },
        "warningInsteadOfFailure = true",
    ),
}


class BuildLifecycleTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, JVM)

    def test_a_bound_maven_plugin_runs_when_ci_verifies(self) -> None:
        spotless = _pom(_plugin("spotless-maven-plugin", "check"))
        self.assertEqual(_maven(self, CODE_FORMATTING, {**spotless, **ci(MAVEN_VERIFY)}).status, Status.PASS)
        # mvn test stops before the verify phase, and an unbound plugin never runs.
        self.assertEqual(_maven(self, CODE_FORMATTING, {**spotless, **ci("mvn test")}).status, Status.FAIL)
        unbound = _pom("<plugin><artifactId>spotless-maven-plugin</artifactId></plugin>")
        self.assertEqual(_maven(self, CODE_FORMATTING, {**unbound, **ci(MAVEN_VERIFY)}).status, Status.FAIL)

    def test_a_gradle_plugin_runs_with_check(self) -> None:
        build = _gradle('plugins {\n    id("com.diffplug.spotless") version "7.0.0"\n}\n')
        self.assertEqual(_gradle_kotlin(self, CODE_FORMATTING, {**build, **ci(GRADLE_CHECK)}).status, Status.PASS)
        self.assertEqual(_gradle_kotlin(self, CODE_FORMATTING, {**build, **ci("./gradlew test")}).status, Status.FAIL)

    def test_spring_java_format_validates_with_the_build(self) -> None:
        """Spring Java Format's Maven `validate` goal, bound to the build, and its Gradle plugin's `checkFormat`, run
        by `check`, fail on unformatted code."""
        maven = _pom(_plugin("spring-javaformat-maven-plugin", "validate"))
        gradle = _gradle('plugins {\n    id("io.spring.javaformat") version "0.0.47"\n}\n')
        cases = {
            "maven": (_maven, {**maven, **ci(MAVEN_VERIFY)}, Status.PASS),
            "gradle": (_gradle_java, {**gradle, **ci("./gradlew build")}, Status.PASS),
            "directly": (
                _maven,
                {**_pom(_plugin("spring-javaformat-maven-plugin")), **ci("mvn spring-javaformat:validate")},
                Status.PASS,
            ),
            "gradle test": (_gradle_java, {**gradle, **ci("./gradlew test")}, Status.FAIL),
            "apply": (_maven, {**maven, **ci("mvn spring-javaformat:apply")}, Status.FAIL),
        }
        for name, (run, files, status) in cases.items():
            with self.subTest(case=name):
                result = run(self, CODE_FORMATTING, files)
                self.assertEqual(result.status, status, result)

    def test_a_convention_plugin_applies_its_plugins(self) -> None:
        convention = {
            "buildSrc/src/main/kotlin/conventions.gradle.kts": 'plugins {\n    id("com.diffplug.spotless")\n}\n',
            **_gradle('plugins {\n    id("conventions")\n}\n'),
        }
        result = _gradle_kotlin(self, CODE_FORMATTING, {**convention, **ci(GRADLE_CHECK)})
        self.assertEqual(
            result, Result.passed("buildSrc/src/main/kotlin/conventions.gradle.kts is defined and CI runs Spotless")
        )

    def test_formatters_run_directly(self) -> None:
        # A goal by its plugin's prefix runs where the POM declares the plugin (upstream #476).
        for command, files in (
            ("mvn spotless:check", _pom(_plugin("spotless-maven-plugin"))),
            ("./gradlew spotlessCheck", {}),
        ):
            with self.subTest(command=command):
                self.assertEqual(self._run(CODE_FORMATTING, {**files, **ci(command)}).status, Status.PASS)
        # Each formatter formats its own language: ktlint and ktfmt Kotlin, google-java-format Java.
        for command in ("ktlint", "ktfmt --set-exit-if-changed src", "./gradlew ktlintCheck"):
            with self.subTest(command=command):
                self.assertEqual(_gradle_kotlin(self, CODE_FORMATTING, ci(command)).status, Status.PASS)
                self.assertEqual(_maven(self, CODE_FORMATTING, ci(command)).status, Status.FAIL)
        java = _maven(self, CODE_FORMATTING, ci("google-java-format --set-exit-if-changed -n src/**/*.java"))
        self.assertEqual(java.status, Status.PASS)
        rewritten = _gradle_kotlin(self, CODE_FORMATTING, ci("ktlint -F"))
        self.assertEqual(
            rewritten.message, "CI runs ktlint but only to rewrite files; nothing fails when they are not formatted"
        )

    def test_tests_are_annotated_or_kotest_specs_under_src_test(self) -> None:
        kotest = {"src/test/kotlin/AppSpec.kt": "class AppSpec : FunSpec({})\n"}
        self.assertEqual(self._run(TESTS_RUN, {**kotest, **ci(GRADLE_CHECK)}).status, Status.PASS)
        self.assertEqual(self._run(TESTS_RUN, kotest).status, Status.FAIL)
        self.assertEqual(
            self._run(TESTS_RUN, {"src/main/java/AppTest.java": "@Test void a() {}\n"}).status, Status.FAIL
        )

    def test_coverage_is_jacoco_or_kover(self) -> None:
        for files in (
            ci("./gradlew test jacocoTestReport"),
            ci("./gradlew koverXmlReport"),
            {**_pom(_plugin("jacoco-maven-plugin", "prepare-agent", "report")), **ci(MAVEN_VERIFY)},
        ):
            with self.subTest(files=files):  # measured, though no threshold enforces it
                result = self._run(COVERAGE, files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertRegex(result.message, "coverage is (measured|reported) with .*, but no threshold fails CI")
        prepared_only = {**_pom(_plugin("jacoco-maven-plugin", "prepare-agent")), **ci(MAVEN_VERIFY)}
        self.assertEqual(self._run(COVERAGE, prepared_only).status, Status.FAIL)

    def test_a_coverage_check_with_a_limit_enforces_it(self) -> None:
        """JaCoCo's check and Kover's verify fail CI below the build's limits (#919): one on branches gates branch
        coverage, one on anything else lines; with none, or at 0, they fail nothing."""
        for case, (files, tool, (status, message)) in COVERAGE_CHECKS.items():
            with self.subTest(case=case):
                result = self._run(COVERAGE, files)
                self.assertEqual((result.status, result.message), (status, message.format(tool)))

    def test_a_coverage_run_measures_lines_and_branches_and_reads_its_limits(self) -> None:
        """A run reads the build's limits; regex-matched in a Gradle script, so heuristic."""
        report = {**_pom(_plugin("jacoco-maven-plugin", "prepare-agent", "report")), **ci(MAVEN_VERIFY)}
        measured = {"line", "line reported", "branch", "branch reported"}
        cases = {
            "report": (report, measured, ("pom.xml",), False),
            "Kover": (COVERAGE_CHECKS["Kover, branches"][0], {*measured, "branch gated"}, ("build.gradle.kts",), True),
            "Kover bound": (
                COVERAGE_CHECKS["Kover, a bound on lines"][0],
                {*measured, "line gated"},
                ("build.gradle.kts",),
                True,
            ),
            "Gradle JaCoCo": (
                COVERAGE_CHECKS["Gradle verification"][0],
                {*measured, "branch gated"},
                ("build.gradle.kts",),
                True,
            ),
            "Maven JaCoCo": (
                COVERAGE_CHECKS["Maven check, branches"][0],
                {*measured, "branch gated"},
                ("pom.xml",),
                False,
            ),
        }
        for case, (files, provides, read, heuristic) in cases.items():
            with self.subTest(case=case), temp_project({"src/main/kotlin/A.kt": "class A\n", **files}) as root:
                [run] = [run for run in make_context(root).facts.of(ToolRun) if run.tool in ("Kover", "JaCoCo")]
                self.assertEqual((set(run.provides["coverage"]), run.read, run.heuristic), (provides, read, heuristic))

    def test_a_coverage_claim_built_in_the_test_gates_what_the_limits_do(self) -> None:
        """`_jvm_coverage` called in the test, so each of its mutants is in force (#919, #812)."""
        claim = _jvm_coverage(
            Wiring(
                report=re.compile("jacocoTestReport"),
                maven_plugin="jacoco-maven-plugin",
                bound_goal=re.compile("report"),
            ),
            Wiring(
                report=re.compile("jacocoTestCoverageVerification"),
                maven_plugin="jacoco-maven-plugin",
                bound_goal=re.compile("check"),
            ),
            "JaCoCo",
        )
        for case, (files, expected, read) in _CLAIM_CASES.items():
            with self.subTest(case=case), temp_project({"src/A.java": "class A {}\n", **files}) as root:
                facts = make_context(root).facts
                [step] = [found for found in facts.of(Command) if "gradlew" in found.line or "mvnw" in found.line]
                run = claim(step, facts) or Run(provides={})
                found = (run.provides, run.ungated, run.unsettled, run.read)
                self.assertEqual(found, (expected.provides, expected.ungated, expected.unsettled, read))

    def test_a_check_switched_off_gates_nothing(self) -> None:
        """A check that does not fail the build, or a rule turned off, gates nothing, as scoverage needs
        `coverageFailOnMinimum` (#920); the switch is named."""
        for case, (files, switch) in _SWITCHED_OFF.items():
            with self.subTest(case=case):
                result = run_as(self, COVERAGE, {"src/main/kotlin/A.kt": "class A\n", **files}, JVM)
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(switch, said(result))
        # A rule turned off leaves the others.
        both = _OFF_VERIFICATION % f"rule {{ enabled = false; {_OFF_LIMIT} }}\nrule {{ {_OFF_LIMIT} }}"
        self.assertEqual(run_as(self, COVERAGE, {**_gradle(both), **_OFF_VERIFY}, JVM).status, Status.PASS)

    def test_a_switch_whose_value_is_not_known_leaves_the_gate_unknown(self) -> None:
        """A switch set to a property or variable may switch the check, or a rule, off: unknown (#812)."""
        for case, (files, switch) in _UNKNOWN_SWITCHES.items():
            with self.subTest(case=case):
                result = run_as(self, COVERAGE, files, JVM)
                self.assertEqual(result.status, Status.UNKNOWN, result)
                self.assertIn(_UNKNOWN_SWITCH.format(switch), said(result))
        both = _jacoco_check("<limit><counter>BRANCH</counter><minimum>${min}</minimum></limit>", "<skip>${s}</skip>")
        result = run_as(self, COVERAGE, both, JVM)
        self.assertIn("${min}, not a number; " + _UNKNOWN_SWITCH.format("skip: ${s}"), said(result))
        for case, files in _SWITCHED_ON.items():
            with self.subTest(case=case):
                self.assertEqual(run_as(self, COVERAGE, files, JVM).status, Status.PASS)

    def test_a_coverage_limit_of_zero_is_named(self) -> None:
        cases = {
            "Kover's minBound": (_KOVER % "minBound(0)", "Kover", "limit.LINE: 0"),
            "Kover's bound": (_KOVER % "bound { minValue = 0 }", "Kover", "limit.LINE: 0"),
            "both": (
                _KOVER % "minBound(0); minBound(0, CoverageUnit.BRANCH)",
                "Kover",
                "limit.LINE: 0, limit.BRANCH: 0",
            ),
            "JaCoCo": (_VERIFICATION % "minimum = 0.0", "JaCoCo", "limit.INSTRUCTION: 0.0"),
        }
        command = {"Kover": GRADLE_CHECK, "JaCoCo": "./gradlew jacocoTestCoverageVerification"}
        for case, (build, tool, low) in cases.items():
            with self.subTest(case=case):
                details = self._run(COVERAGE, {**_gradle(build), **ci(command[tool])}).details
                self.assertEqual(details[-1], f"{tool}'s threshold fails no run ({low}): in place but not enforced")


class WarningTests(unittest.TestCase):
    def test_java_needs_xlint_all(self) -> None:
        flags = _pom("<plugin><compilerArgs><arg>-Xlint:all</arg><arg>-Werror</arg></compilerArgs></plugin>")
        result = _maven(self, COMPILER_WARNINGS, {**flags, **ci("mvn test")})
        self.assertEqual(result, Result.passed("strict JVM compiler warnings are enabled: -Xlint, -Xlint:all"))
        self.assertEqual(_maven(self, WARNINGS_AS_ERRORS, {**flags, **ci("mvn test")}).status, Status.PASS)
        # The build's settings are the project's, whether or not CI builds it.
        self.assertEqual(_maven(self, COMPILER_WARNINGS, flags).status, Status.PASS)

    def test_kotlin_warns_by_default_and_fails_on_warnings_when_told(self) -> None:
        build = _gradle('plugins { kotlin("jvm") }\nkotlin { compilerOptions { allWarningsAsErrors = true } }\n')
        files = {**build, **ci("./gradlew build")}
        expected = Result.passed("strict JVM compiler warnings are enabled: Kotlin's default warnings")
        self.assertEqual(_gradle_kotlin(self, COMPILER_WARNINGS, files), expected)
        result = _gradle_kotlin(self, WARNINGS_AS_ERRORS, files)
        self.assertEqual(result, Result.passed("warnings are treated as errors with allWarningsAsErrors"))

    def test_mixed_java_and_kotlin_are_each_judged_by_their_own_warnings(self) -> None:
        files = {"src/main/java/A.java": "", **_gradle('plugins { kotlin("jvm") }\n'), **ci("./gradlew build")}
        result = _gradle_kotlin(self, COMPILER_WARNINGS, files)
        self.assertEqual(
            result.message,
            "Java: no JVM compiler warnings found; enable at least -Xlint, -Xlint:all; "
            "Kotlin: strict JVM compiler warnings are enabled: Kotlin's default warnings",
        )


class SecurityTests(unittest.TestCase):
    def test_dependency_check_runs_bound_or_as_a_task(self) -> None:
        guava = "<dependency><artifactId>guava</artifactId></dependency>"
        bound = {**_pom(_plugin("dependency-check-maven", "aggregate"), guava), **ci(MAVEN_VERIFY)}
        declared = _pom(dependencies=guava)
        task, script = ci("./gradlew dependencyCheckAnalyze"), ci("dependency-check.sh --scan .")
        for files in (bound, {**declared, **task}, {**declared, **script}):
            with self.subTest(files=files):
                self.assertEqual(run_as(self, DEPENDENCY_AUDIT, files, JVM).status, Status.PASS)
        # The Gradle plugin adds no task to check.
        applied = {**declared, **_gradle('plugins { id("org.owasp.dependencycheck") }\n'), **ci(GRADLE_CHECK)}
        self.assertEqual(run_as(self, DEPENDENCY_AUDIT, applied, JVM).status, Status.FAIL)

    def test_security_lints_are_find_security_bugs_or_pmd_security_rules(self) -> None:
        pmd = "<plugin><artifactId>maven-pmd-plugin</artifactId><ruleset>category/java/security.xml</ruleset></plugin>"
        files = {**_pom(pmd), **ci(MAVEN_VERIFY)}
        # PMD's security rules count where PMD runs: its check goal, here.
        self.assertEqual(_maven(self, SECURITY_SCANNING, files).status, Status.FAIL)
        result = _maven(self, SECURITY_SCANNING, {**_pom(pmd), **ci("mvn pmd:check")})
        self.assertEqual(result, Result.passed("CI scans the code for security problems with PMD security rules"))
        findsecbugs = _pom(
            _plugin("spotbugs-maven-plugin", "check") + "<plugin><artifactId>findsecbugs-plugin</artifactId></plugin>"
        )
        bugs = _maven(self, SECURITY_SCANNING, {**findsecbugs, **ci(MAVEN_VERIFY)})
        self.assertEqual(bugs, Result.passed("CI scans the code for security problems with Find Security Bugs"))
        # A plugin with no execution bound to its check goal never runs; once bound, mvn verify runs it.
        self.assertEqual(
            _maven(self, STATIC_ANALYSIS, files),
            Result.failed("PMD is configured (pom.xml) but does not run", JVM_HINT),
        )
        bound = {**_pom(_plugin("maven-pmd-plugin", "check")), **ci(MAVEN_VERIFY)}
        self.assertEqual(_maven(self, STATIC_ANALYSIS, bound), Result.passed("PMD (pom.xml) runs"))

    def test_any_analyzer_of_the_language_counts_as_static_analysis(self) -> None:
        spotbugs = {**_pom(_plugin("spotbugs-maven-plugin")), **ci("mvn spotbugs:check")}
        self.assertEqual(run_as(self, STATIC_ANALYSIS, spotbugs, JVM).status, Status.PASS)
        # Error Prone, PMD and Checkstyle analyse Java; detekt analyses Kotlin.
        error_prone = {**_gradle('plugins { id("net.ltgt.errorprone") }\n'), **ci(GRADLE_CHECK)}
        self.assertEqual(_maven(self, STATIC_ANALYSIS, error_prone).status, Status.PASS)
        self.assertEqual(_gradle_kotlin(self, STATIC_ANALYSIS, error_prone).status, Status.FAIL)
        self.assertEqual(_gradle_kotlin(self, STATIC_ANALYSIS, ci("./gradlew detekt")).status, Status.PASS)
        self.assertEqual(_maven(self, STATIC_ANALYSIS, ci("./gradlew detekt")).status, Status.FAIL)
        # PMD's copy-paste detector is not its static analysis.
        self.assertEqual(_maven(self, STATIC_ANALYSIS, ci("pmd cpd --minimum-tokens 100")).status, Status.FAIL)

    def test_detekt_cli_runs_detekt(self) -> None:
        """detekt-cli installed by an action and run in a step runs detekt (upstream #471)."""
        config = {"detekt/detekt-config.yml": "complexity:\n  active: true\n"}
        line = "detekt-cli --build-upon-default-config --config detekt/detekt-config.yml --input src/main/kotlin"
        self.assertEqual(
            _gradle_kotlin(self, STATIC_ANALYSIS, {**config, **ci(line)}),
            Result.passed("detekt (detekt/detekt-config.yml) runs"),
        )
        baseline = _gradle_kotlin(self, STATIC_ANALYSIS, {**config, **ci("detekt-cli --create-baseline")})
        self.assertIn(
            "detekt runs in CI but checks nothing (it only writes a baseline of what it finds)", baseline.details
        )

    def test_detekt_cli_on_the_changed_files_reaches_what_is_not_known(self) -> None:
        """detekt-cli given the changed files (`--input "$CHANGED_FILES_INPUT"`) reaches what is not known: unknown
        unless unknowns are allowed, never "does not run" nor all of the code."""
        line = (
            "detekt-cli --build-upon-default-config --config detekt/detekt-config.yml "
            '--plugins detekt/detekt-formatting-1.23.8.jar --input "$CHANGED_FILES_INPUT"'
        )
        files = {
            "settings.gradle.kts": "",
            "build.gradle.kts": "",
            "src/main/kotlin/App.kt": "class App\n",
            "detekt/detekt-config.yml": "complexity:\n  active: true\n",
            **ci(line),
        }
        with temp_project(files) as root:
            result = STATIC_ANALYSIS.run(make_context(root))
            allowed = STATIC_ANALYSIS.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(result.status, Status.UNKNOWN, result)
        self.assertIn("not read: what detekt reaches: its files are `$CHANGED_FILES_INPUT`", result.details)
        self.assertEqual(allowed.status, Status.PASS, allowed)

    def test_detekt_is_given_its_files_by_input(self) -> None:
        """detekt's `--input` takes the paths it checks, comma-separated."""
        sources = {"src/main/kotlin/App.kt": "class App\n", "src/test/kotlin/AppTest.kt": "class AppTest\n"}
        for line, paths in (
            ("detekt-cli --input src/main/kotlin,src/test/kotlin", ("src/main/kotlin", "src/test/kotlin")),
            ("detekt --input=src/main/kotlin --config detekt.yml", ("src/main/kotlin",)),
            ("detekt-cli -i src/test/kotlin/AppTest.kt", ("src/test/kotlin/AppTest.kt",)),
        ):
            with self.subTest(line=line), temp_project({"build.gradle.kts": "", **sources, **ci(line)}) as root:
                [run] = make_context(root).facts.where(ToolRun, tool="detekt")
                self.assertEqual(run.paths, paths)

    def test_a_checkstyle_configuration_with_a_module_that_analyses_code_configures_it(self) -> None:
        self.assertEqual(
            _maven(self, STATIC_ANALYSIS, CHECKSTYLE),
            Result.failed("Checkstyle is configured (config/checkstyle/checkstyle.xml) but does not run", JVM_HINT),
        )
        structure_only = {
            "config/checkstyle/checkstyle.xml": '<module name="Checker"><module name="TreeWalker"/></module>'
        }
        self.assertEqual(
            _maven(self, STATIC_ANALYSIS, structure_only), Result.failed("no static analyzer runs", JVM_HINT)
        )


JVM_HINT = (
    "consider running SpotBugs (spotbugs-maven-plugin bound to check, or the com.github.spotbugs Gradle plugin), "
    "PMD (maven-pmd-plugin bound to check, or Gradle's pmd plugin), Checkstyle (maven-checkstyle-plugin bound to "
    "check, or Gradle's checkstyle plugin) or Error Prone (a compiler plugin, run by every build) in CI"
)
CHECKSTYLE = {
    "config/checkstyle/checkstyle.xml": '<module name="MethodLength"><property name="max" value="40"/></module>'
}


class FunctionLimitTests(unittest.TestCase):
    """Checkstyle measures Java, and detekt Kotlin."""

    def _java(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "Maven Java", FUNCTION_LIMITS, files)

    def _kotlin(self, files: dict[str, str]) -> Result:
        return run_in_layout(self, "Gradle Kotlin", FUNCTION_LIMITS, files)

    def test_checkstyle_method_length_limits_methods_when_checkstyle_runs(self) -> None:
        result = self._java({**CHECKSTYLE, **ci("mvn checkstyle:check")})
        expected = "function length is limited with Checkstyle's MethodLength (config/checkstyle/checkstyle.xml)"
        self.assertEqual(result, Result.passed(expected))
        warned = self._java(CHECKSTYLE)
        self.assertEqual(
            warned.message,
            "config/checkstyle/checkstyle.xml limits function length, but CI does not run Checkstyle's MethodLength",
        )
        unreadable = self._java({"config/checkstyle/checkstyle.xml": "<module", **ci("mvn checkstyle:check")})
        self.assertEqual(unreadable.status, Status.UNKNOWN)

    def test_detekt_limits_methods_unless_long_method_is_off(self) -> None:
        self.assertEqual(
            self._kotlin(ci("./gradlew detekt")), Result.passed("function length is limited with detekt's LongMethod")
        )
        detekt = "config/detekt/detekt.yml"
        threshold = {detekt: "complexity:\n  LongMethod:\n    threshold: 40\n", **ci("./gradlew detekt")}
        self.assertEqual(
            self._kotlin(threshold), Result.passed(f"function length is limited with detekt's LongMethod ({detekt})")
        )
        for config in (
            "complexity:\n  LongMethod:\n    active: false\n    threshold: 40\n",
            "complexity:\n  active: false\n",
        ):
            with self.subTest(config=config):
                self.assertEqual(self._kotlin({detekt: config, **ci("./gradlew detekt")}).status, Status.FAIL)


class DependencyAndOutputTests(unittest.TestCase):
    def test_declared_dependencies_must_be_verified(self) -> None:
        declared = _pom(dependencies="<dependency><artifactId>guava</artifactId></dependency>")
        expected = Result.warned(
            "dependencies are declared in pom.xml (Maven) but not locked", MAVEN_PACKAGES.lock_hint, cause="core-only"
        )
        self.assertEqual(_maven(self, DEPENDENCY_MANAGEMENT, declared), expected)
        config = {**declared, ".mvn/maven.config": "--strict-checksums\n"}
        locked = _maven(self, DEPENDENCY_MANAGEMENT, config)
        self.assertEqual(locked.message, "dependencies are declared in pom.xml (Maven) and locked in .mvn/maven.config")
        lax = _maven(self, DEPENDENCY_MANAGEMENT, {**declared, ".mvn/maven.config": "-B\n"})
        self.assertEqual(lax.status, Status.WARN)
        in_ci = _maven(self, DEPENDENCY_MANAGEMENT, {**declared, **ci("./mvnw -B --strict-checksums verify")})
        self.assertEqual(in_ci.status, Status.PASS)

    def test_gradle_verification_metadata_locks_dependencies(self) -> None:
        build = _gradle('dependencies {\n    implementation("com.google.guava:guava:33.4.8-jre")\n}\n')
        files = {**build, "gradle/verification-metadata.xml": "<verification-metadata/>"}
        result = _gradle_kotlin(self, DEPENDENCY_MANAGEMENT, files)
        self.assertEqual(
            result.message,
            "dependencies are declared in build.gradle.kts (Gradle) and locked in gradle/verification-metadata.xml",
        )
        unverified = _gradle_kotlin(self, DEPENDENCY_MANAGEMENT, build)
        self.assertEqual(unverified.details, (GRADLE_PACKAGES.lock_hint,))
        self.assertEqual(_gradle_kotlin(self, DEPENDENCY_MANAGEMENT, {}).message, "no dependencies are declared")

    def test_each_build_system_ignores_its_own_output_and_the_class_files(self) -> None:
        self.assertEqual(_maven(self, VCS_IGNORE, {".gitignore": "target/\n*.class\n"}).status, Status.PASS)
        self.assertEqual(_maven(self, VCS_IGNORE, {".gitignore": "build/\n*.class\n"}).status, Status.WARN)
        self.assertEqual(_gradle_kotlin(self, VCS_IGNORE, {".gitignore": "/build\n*.class\n"}).status, Status.PASS)
        self.assertEqual(_gradle_kotlin(self, VCS_IGNORE, {".gitignore": "target/\n*.class\n"}).status, Status.WARN)
        # Maven compiles the classes into target/: ignoring it ignores them (#236).
        self.assertEqual(_maven(self, VCS_IGNORE, {".gitignore": "target/\n"}).status, Status.PASS)

    def test_class_files_are_outputs_without_a_build_system(self) -> None:
        with temp_project({"src/App.java": "", "src/App.class": ""}) as root:
            result = COMMITTED_ARTIFACTS.run(make_context(root))
        self.assertEqual(result.message, "1 build output is committed")

    def test_the_platform_matrix_counts_jdk_versions(self) -> None:
        files = {
            GITHUB_WORKFLOW: """\
                jobs:
                  linux:
                    runs-on: ubuntu-latest
                    container: maven:3.9-eclipse-temurin-21
                    steps:
                      - run: mvn verify
                  windows:
                    runs-on: windows-latest
                    steps:
                      - uses: actions/setup-java@v4
                        with:
                          java-version: "17"
                      - run: ./gradlew.bat build
                """
        }
        result = run_as(self, PLATFORM_MATRIX, files, JVM)
        self.assertIn("2 JDK versions (17, 21)", result.message)

    def test_the_test_jdk_a_build_property_chooses_is_the_jobs(self) -> None:
        """The JDK a build property names for the tests (`-Pmockito.test.java`, `-Ptest.java.version`,
        `-Dsurefire.toolchain.version`) is the job's (#277)."""
        for option in ("-Pmockito.test.java", "-Ptest.java.version", "-Dsurefire.toolchain.version"):
            with self.subTest(option=option):
                files = {
                    GITHUB_WORKFLOW: f"""\
                        jobs:
                          java:
                            runs-on: ubuntu-latest
                            strategy:
                              matrix:
                                java: [11, 17, 21]
                            steps:
                              - uses: actions/setup-java@v4
                                with:
                                  java-version: 17
                              - run: ./gradlew {option}=${{{{ matrix.java }}}} build
                        """
                }
                result = run_as(self, PLATFORM_MATRIX, files, JVM)
                self.assertIn("3 JDK versions (11, 17, 21)", result.message)
                self.assertIn(".github/workflows/ci.yml: java (11): linux / 11", result.details)


class ClassFileTests(unittest.TestCase):
    """Maven and Gradle compile into target/ and build/, so ignoring those ignores the classes; javac and Ant put
    them beside the sources, so *.class itself must be ignored."""

    def _vcs_ignore(self, files: dict[str, str]) -> Result:
        with temp_project({"src/main/java/A.java": "class A {}\n", **files}) as root:
            return checks_named("vcs-ignore")[0].run(make_context(root))

    def test_a_maven_or_gradle_build_directory_holds_the_classes(self) -> None:
        maven = {"pom.xml": "<project/>\n", ".gitignore": "target\n"}
        for files in (maven, {"build.gradle": "", ".gitignore": "build/\n.gradle/\n"}):
            with self.subTest(files=sorted(files)):
                result = self._vcs_ignore(files)
                self.assertNotIn("*.class", " ".join((result.message, *result.details)), result)

    def test_classes_compiled_without_a_build_tool_must_be_ignored(self) -> None:
        result = self._vcs_ignore({".gitignore": "out/\n"})
        self.assertIn("consider ignoring *.class", result.details)


class CheckSwitchedOffTests(unittest.TestCase):
    """The switches that turn JaCoCo's and Kover's checks off, read where they are (#919)."""

    def test_a_pom_s_switches_are_settings_of_its_file(self) -> None:
        plugin = xml_root(
            "Maven",
            "pom.xml",
            "<plugin><configuration><haltOnFailure> false </haltOnFailure><skip/><skip>true</skip>"
            "<haltOnFailure>true</haltOnFailure></configuration></plugin>",
        )
        assert not isinstance(plugin, Unknown)  # noqa: S101 - the POM parses
        found = coverage_limits.pom_limits("pom.xml", "jacoco-maven-plugin", plugin)
        self.assertEqual(
            list(found), list(settings("JaCoCo", "pom.xml", [("off", "haltOnFailure: false"), ("off", "skip: true")]))
        )

    def test_a_gradle_script_s_switches_are_heuristic_settings_of_its_file(self) -> None:
        text = (
            "violationRules {\n  isFailOnViolation  =\n false\n}\n"
            "kover { verify { warningInsteadOfFailure .set( true ) } }"
        )
        expected = [("off", "isFailOnViolation = false")], [("off", "warningInsteadOfFailure .set( true )")]
        found = list(coverage_limits.gradle_limits("b.gradle.kts", text))
        self.assertEqual(
            found,
            [
                *settings("JaCoCo", "b.gradle.kts", expected[0], heuristic=True),
                *settings("Kover", "b.gradle.kts", expected[1], heuristic=True),
            ],
        )

    def test_every_rule_turned_off_loses_its_limits_and_every_unknown_switch_is_named(self) -> None:
        def rule(counter: str, switch: str) -> str:
            return f'rule {{ {switch}\nlimit {{ counter = "{counter}"; minimum = 0.8 }} }}'

        text = "\n".join(
            [
                rule("LINE", "isEnabled = false"),
                rule("METHOD", "enabled = false"),
                rule("BRANCH", "isEnabled = true"),
                rule("CLASS", "isEnabled = a"),
                rule("COMPLEXITY", "isEnabled = b"),
            ]
        )
        found = [(setting.key, setting.value) for setting in coverage_limits.gradle_limits("b.gradle", text)]
        limits = [("limit.BRANCH", "0.8"), ("limit.CLASS", "0.8"), ("limit.COMPLEXITY", "0.8")]
        self.assertEqual(found, [*limits, ("unsettled", "isEnabled = a"), ("unsettled", "isEnabled = b")])

    def test_kotlin_s_booleans_are_lower_case(self) -> None:
        found = coverage_limits.gradle_limits("b.gradle.kts", "isFailOnViolation = False")
        self.assertEqual([setting.key for setting in found], ["unsettled"])

    def test_only_the_rule_turned_off_loses_its_limits(self) -> None:
        """A rule ends at its own closing brace, past the blocks in it, and the switch may follow them."""
        kept = 'rule { limit { counter = "BRANCH"; minimum = 0.8 } }'
        dropped = (
            'rule { limit { counter = "LINE"; minimum = 0.9 }\n'
            '  limit { counter = "METHOD"; minimum = 0.5 }\n  isEnabled = false }'
        )
        for text in (f"{kept}\n{dropped}", f"{dropped}\n{kept}"):
            with self.subTest(text=text):
                found = [setting.key for setting in coverage_limits.gradle_limits("b.gradle", text)]
                self.assertEqual(found, ["limit.BRANCH"])

    def test_every_switch_is_named_and_reads_the_limits_it_drops(self) -> None:
        off = [*settings("JaCoCo", "pom.xml", [("off", "haltOnFailure: false"), ("off", "skip: true")])]
        limit = [*settings("JaCoCo", "pom.xml", [("limit.BRANCH", "minimum 0.8")])]
        unsettled = [*settings("JaCoCo", "pom.xml", [("unsettled", "skip: ${s}")])]
        facts = Facts([*limit, *unsettled, *off])
        found = coverage_limits.limited("JaCoCo", facts, ("mvn", "-Djacoco.skip", "-Djacoco.haltOnFailure=$H"))
        self.assertEqual(
            found, (((), "haltOnFailure: false, skip: true, -Djacoco.skip", ""), (*limit, *unsettled, *off), "")
        )

    def test_every_switch_that_may_turn_the_check_off_is_named(self) -> None:
        unsettled = [
            *settings("JaCoCo", "pom.xml", [("unsettled", "skip: ${s}"), ("unsettled", "haltOnFailure: ${h}")])
        ]
        limit = [*settings("JaCoCo", "pom.xml", [("limit.BRANCH", "0.8")])]
        gates, read, why = coverage_limits.limited("JaCoCo", Facts([*limit, *unsettled]), ("mvn", "-Djacoco.skip=$S"))
        self.assertEqual(gates, ((Granularity.BRANCH,), "", ""))
        self.assertEqual(read, (*limit, *unsettled))
        expected = "skip: ${s}, haltOnFailure: ${h}, -Djacoco.skip=$S"
        self.assertEqual(why, f"whether the coverage check fails the build: {expected}, not true or false")

    def test_only_a_property_that_switches_the_tool_s_check_off_is_named(self) -> None:
        unknown = "whether the coverage check fails the build: {}, not true or false"
        cases = {
            ("-Djacoco.skip",): ("-Djacoco.skip", ""),
            ("-Djacoco.skip=TRUE", "-Djacoco.haltOnFailure=False"): (
                "-Djacoco.skip=TRUE, -Djacoco.haltOnFailure=False",
                "",
            ),
            ("-Djacoco.skip=false", "-Djacoco.haltOnFailure", "-Dkover.skip=true", "-Dother=$X"): ("", ""),
            ("jacoco.skip=true", "x-Djacoco.skip", "-Djacoco.skip=true=x", "-Djacoco.skip="): (
                "",
                unknown.format("-Djacoco.skip=true=x, -Djacoco.skip="),
            ),
        }
        for argv, (off, unsettled) in cases.items():
            with self.subTest(argv=argv):
                (_, ungated, _), _, why = coverage_limits.limited("JaCoCo", Facts([]), argv)
                self.assertEqual((ungated, why), (off, unsettled))
        self.assertEqual(coverage_limits.limited("Kover", Facts([]), ("-Dkover.skip",))[0][1], "-Dkover.skip")


class MavenPluginTests(unittest.TestCase):
    """The plugins a POM declares, read as Maven settings, with its artifact and its parent's."""

    _POM = (
        "<project><parent><artifactId>base</artifactId></parent><artifactId> app </artifactId><build><plugins>"
        "<plugin><artifactId>jacoco-maven-plugin</artifactId><executions><execution><goals><goal>check</goal><goal/>"
        "</goals></execution></executions></plugin><plugin><artifactId>pitest-maven</artifactId><configuration>"
        "<mutationThreshold>80</mutationThreshold></configuration></plugin><plugin><version>1</version></plugin>"
        "</plugins></build>"
    )

    def _read(self, pom: str) -> list[tuple[str, str, str, object, bool]]:
        with temp_project({"sub/pom.xml": pom}) as root:
            found = make_context(root).facts.of(Setting)
        wanted = (setting for setting in found if setting.tool in ("Maven", "PIT"))
        return [(setting.path, setting.tool, setting.key, setting.value, setting.heuristic) for setting in wanted]

    def test_each_named_plugin_is_read_with_its_goals(self) -> None:
        expected = [
            ("Maven", "plugin.jacoco-maven-plugin", ("check", "")),
            ("Maven", "plugin.pitest-maven", ()),
            ("PIT", "mutationThreshold", "80"),
            ("Maven", "artifact", "app"),
            ("Maven", "parent", "base"),
        ]
        found = self._read(f"{self._POM}</project>")
        self.assertEqual(found, [("sub/pom.xml", tool, key, value, False) for tool, key, value in expected])

    def test_a_pom_s_namespace_is_dropped(self) -> None:
        namespaced = self._POM.replace("<project>", '<project xmlns="http://maven.apache.org/POM/4.0.0">')
        self.assertEqual(self._read(f"{namespaced}</project>"), self._read(f"{self._POM}</project>"))
        self.assertNotEqual(self._read(f"{namespaced}</project>"), [])

    def test_a_pom_that_does_not_parse_is_matched(self) -> None:
        expected = [("plugin.jacoco-maven-plugin", ("check",)), ("plugin.pitest-maven", ())]
        found = self._read(self._POM)
        self.assertEqual(found, [("sub/pom.xml", "Maven", key, value, True) for key, value in expected])


class KotlinDefaultWarningsTests(unittest.TestCase):
    """kotlinc warns by default: the core is CI compiling Kotlin with its defaults not lowered, and there is no rest
    (docs/rules.md section 2, #871)."""

    HINT = "compile Kotlin in CI (Gradle or Maven), keeping its default warnings (no suppressWarnings or -nowarn)"
    PLUGIN = 'plugins { kotlin("jvm") }\n'

    def _run(self, build: str, line: str) -> Result:
        return _gradle_kotlin(self, COMPILER_WARNINGS, {**_gradle(build), **ci(line)})

    def test_a_ci_build_compiling_kotlin_keeps_the_defaults(self) -> None:
        lines = (
            "./gradlew build",
            "gradle assembleDebug",
            "./gradlew :app:testDebugUnitTest",
            "./gradlew compileKotlin",
            "./gradlew connectedCheck",
            "mvn verify",
            "./mvnw -B package",
            "kotlinc src -d out",
        )
        passed = Result.passed("strict JVM compiler warnings are enabled: Kotlin's default warnings")
        self.assertEqual([self._run(self.PLUGIN, line) for line in lines], [passed] * len(lines))

    def test_the_ci_build_is_where_they_are_found(self) -> None:
        """The JVM builds are judged whole: the core is found in CI."""
        with temp_project(
            {**_gradle(self.PLUGIN), "src/main/kotlin/A.kt": "class A\n", **ci("./gradlew build")}
        ) as root:
            [answer] = warning_answers("Kotlin", make_context(root).facts).units
        self.assertEqual(answer.compiled[0].found, (("Kotlin's default warnings", ("CI",)),))

    def test_any_plugin_spelling_counts_once_ci_compiles(self) -> None:
        builds = ("plugins { alias(libs.plugins.kotlin.multiplatform) }\n", 'plugins { kotlin("android") }\n', "")
        found = [self._run(build, "./gradlew check").status for build in builds]
        self.assertEqual(found, [Status.PASS] * 3)

    def test_without_a_compiling_ci_command_there_is_no_core(self) -> None:
        lines = ("./gradlew clean", "./gradlew dependencies", "./gradlew", "mvn validate", "sdk install gradle")
        failed = Result.failed("no JVM compiler warnings found; enable at least Kotlin's default warnings", self.HINT)
        self.assertEqual([self._run(self.PLUGIN, line) for line in lines], [failed] * len(lines))

    def test_settings_lowering_them_fail_naming_where(self) -> None:
        lowered = (
            "kotlin { compilerOptions { suppressWarnings.set(true) } }\n",
            "kotlinOptions { suppressWarnings = true }\n",
            'kotlin { compilerOptions { freeCompilerArgs.add("-nowarn") } }\n',
        )
        failed = Result.failed(
            "no JVM compiler warnings found; enable at least Kotlin's default warnings",
            self.HINT,
            "Kotlin's default warnings: missing in build.gradle.kts",
        )
        found = [self._run(self.PLUGIN + more, "./gradlew build") for more in lowered]
        self.assertEqual(found, [failed] * 3)
        kept = (
            "kotlinOptions { suppressWarnings = false }\n",
            "kotlin { compilerOptions { allWarningsAsErrors = true } }\n",
        )
        self.assertEqual([self._run(self.PLUGIN + more, "./gradlew build").status for more in kept], [Status.PASS] * 2)

    def test_the_maven_plugin_s_nowarn_lowers_them(self) -> None:
        configured = "<plugin><artifactId>kotlin-maven-plugin</artifactId><configuration>{}</configuration></plugin>"
        lowered = ("<nowarn>true</nowarn>", "<args><arg>-nowarn</arg></args>")
        files = [
            {**_pom(configured.format(each)), "src/main/kotlin/A.kt": "class A\n", **ci("mvn verify")}
            for each in lowered
        ]
        found = []
        for each in files:
            with temp_project(each) as root:
                found.append(COMPILER_WARNINGS.run(make_context(root)).details[-1])
        self.assertEqual(found, ["Kotlin's default warnings: missing in pom.xml"] * 2)


class JavaLintTests(unittest.TestCase):
    """javac's core is -Xlint, the recommended warnings; -Xlint:all is the rest (docs/rules.md section 2, #871)."""

    def _run(self, args: str) -> Result:
        flags = _pom(f"<plugin><compilerArgs>{args}</compilerArgs></plugin>")
        return _maven(self, COMPILER_WARNINGS, {**flags, **ci("mvn test")})

    def test_bare_xlint_is_the_core_alone(self) -> None:
        self.assertEqual(
            self._run("<arg>-Xlint</arg>"),
            Result.warned(
                "missing JVM compiler warnings: -Xlint:all", "found -Xlint", "enable -Xlint:all", cause="core-only"
            ),
        )

    def test_xlint_all_is_both_and_one_named_warning_neither(self) -> None:
        found = [
            self._run(args).status
            for args in ("<arg>-Xlint:all</arg>", "<arg>-Xlint:all,-serial</arg>", "<arg>-Xlint:unchecked</arg>")
        ]
        self.assertEqual(found, [Status.PASS, Status.PASS, Status.FAIL])


class GradleDefaultTasksTests(unittest.TestCase):
    """A bare gradle runs the build script's defaultTasks, where it runs or `-p` names (#966)."""

    KTS = 'defaultTasks("build")\n'

    def _expanded(self, files: dict[str, str], line: str, directory: str | None = None) -> object:
        from project_validator.ecosystems.jvm import _gradle_default_tasks
        from tests.support import command

        with temp_project(files) as root:
            return _gradle_default_tasks(replace(command(line), directory=directory), make_context(root))

    def test_the_tasks_come_from_the_script_where_gradle_runs(self) -> None:
        from project_validator.facts import Origin
        from project_validator.facts.expansion import Invocation

        for files, line, directory, script in (
            ({"build.gradle.kts": self.KTS}, "./gradlew", None, "build.gradle.kts"),
            ({"build.gradle.kts": 'defaultTasks(\n    "build",\n)\n'}, "./gradlew", None, "build.gradle.kts"),
            (
                {"build.gradle": "defaultTasks 'build'\ntasks.register('x') { dependsOn('test') }\n"},
                "gradle",
                None,
                "build.gradle",
            ),
            ({"ci/build.gradle.kts": self.KTS}, "gradle", "ci", "ci/build.gradle.kts"),
            ({"ci/app/build.gradle.kts": self.KTS}, "gradle -p app", "ci", "ci/app/build.gradle.kts"),
            ({"app/build.gradle.kts": self.KTS}, "gradle --project-dir app", None, "app/build.gradle.kts"),
        ):
            with self.subTest(line=line, directory=directory):
                argv = (*line.split(), "build")
                origin = Origin(path=script, at=("defaultTasks",))
                expected = [Invocation(argv=argv, line=f"{script}'s defaultTasks", origin=origin)]
                self.assertEqual(self._expanded(files, line, directory), expected)

    def test_nothing_is_added_without_default_tasks_or_to_another_command(self) -> None:
        for files, line in (
            ({"build.gradle.kts": "defaultTasks()\n"}, "gradle"),
            ({"build.gradle.kts": ""}, "gradle"),
            ({"build.gradle.kts": self.KTS}, "gradle test"),
            ({"build.gradle.kts": self.KTS}, "ant"),
        ):
            with self.subTest(files=files, line=line):
                self.assertIsNone(self._expanded(files, line))
