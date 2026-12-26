# JVM

Learn more: [JVM](https://en.wikipedia.org/wiki/Java_virtual_machine), [Groovy](https://groovy-lang.org/),
[Java](https://dev.java/), [Kotlin](https://kotlinlang.org/).

Java, Kotlin and Groovy, recognised by `.java`, `.kt` and `.groovy` sources and Maven (`pom.xml`) or Gradle builds.
Tools that read compiled classes (SpotBugs, JaCoCo, PIT) and Spotless judge Groovy too; compiler options and lizard do
not. A plugin bound to the build counts where CI runs that build (`mvn verify`, `gradle check`); Gradle convention
plugins (`buildSrc`) are read.

## `tests-run`

`@Test` methods, JUnit 3 `TestCase` classes, Kotest specs or Spock specifications under `src/test/java`, `kotlin` or
`groovy` (or another test source set), run by `mvn test` / `verify` or `gradle test` / `check` / `build`.

## `fuzz-testing`

Jazzer (`@FuzzTest` methods or `fuzzerTestOneInput`), run by the `jazzer` command, or by a Maven or Gradle test command
with `JAZZER_FUZZ=1` in the environment (without it only the seed inputs run). Property-based: jqwik, junit-quickcheck.
Committed JUnit seeds (`src/test/resources/<package>/<Class>Inputs/`), a corpus directory the `jazzer` command is
given, or one restored by `actions/cache` is a kept corpus; without one, WARN.

## `coverage`

JaCoCo (`jacoco:report`, `jacocoTestReport`, or its Maven plugin's `report` goal bound) or Kover (a `kover…Report` task,
or its plugin).
Thresholds: JaCoCo's check (`jacoco:check`, its Maven plugin's `check` goal bound, or `jacocoTestCoverageVerification`)
and Kover's verify (`koverVerify`, its Maven `verify` goal, or `check` with its Gradle plugin), with a limit in the build:
on branches, it gates branch coverage; on anything else (instructions, lines, methods), line coverage. With no limit,
they fail nothing, nor when switched off (`haltOnFailure` or `skip` in the Maven plugin, `-Djacoco.skip`,
`isFailOnViolation = false`, Kover's `warningInsteadOfFailure = true`); a rule turned off (`isEnabled = false`,
Kover's `disabled = true`) has no limits. A switch set to what is not `true` or `false` (`${skipCoverage}`) leaves
the gate unknown.

## `platform-matrix`

The toolchains are JDK versions. A test toolchain property overrides the JDK set up: `-Pmockito.test.java=11`,
`-Ptest.java.version=11`, `-Dsurefire.toolchain.version=11`.

## `compiler-warnings`

Java: the core is javac's `-Xlint` (the recommended warnings), the rest `-Xlint:all`; one named warning
(`-Xlint:unchecked`) is neither. Kotlin: the core is kotlinc's default warnings, with no rest. CI compiles Kotlin
(`kotlinc`, a Gradle task such as `build`, `assemble*`, `test*` or `compile*`, or a Maven phase from `compile` on;
`policy/warning_cores.toml` `[kotlin]`), and nothing lowers them: `suppressWarnings = true`, `-nowarn` or the Maven
plugin's `<nowarn>true</nowarn>`. Lowered, the check fails naming the file
([#871](https://github.com/found-empty/emptyproof/issues/871)).

## `warnings-as-errors`

`-Werror` for javac or kotlinc, maven-compiler-plugin's `<failOnWarning>true</failOnWarning>`, or Kotlin's
`allWarningsAsErrors`.

## `mutation-testing`

PIT: `mvn pitest:mutationCoverage`, the `pitest` Gradle task, `pitest-maven` with a `mutationCoverage` goal bound, or a
Gradle task depending on `pitest` (the plugin does not attach it to `check`: add `check.dependsOn("pitest")`). Changes
only: `pitest:scmMutationCoverage` or `-DwithHistory`. It counts only when it fails on survivors: `mutationThreshold` or
`testStrengthThreshold` above 0, or `maxSurviving` of 0 or more (plugin configuration, Gradle `pitest` block, or
`-D`); `coverageThreshold` is line coverage.

## `code-formatting`

Java and Kotlin: Spotless (`spotless:check`, `spotlessCheck`, or the plugin bound) or fmt-maven-plugin. Java:
`google-java-format --set-exit-if-changed`. Kotlin: `ktfmt --set-exit-if-changed`, or ktlint without `-F`
(`ktlintCheck`). Spring Java Format counts but is not suggested.

## `function-limits`

Java: lizard, or Checkstyle's `MethodLength` module (its `max` is not read). Kotlin: lizard, or detekt's `LongMethod`
(on by default).

## `static-analysis`

SpotBugs (Java and Kotlin); PMD, Checkstyle and Error Prone (Java); detekt (Kotlin). Each by its goal or task
(`spotbugs:check`, `pmd:check`, `checkstyleMain`, `detekt`), its plugin bound, or detekt's CLI. Error Prone runs on
every build that compiles.

## `copy-paste-detection`

PMD CPD (`pmd cpd`), jscpd with a `threshold`, Duplo, Simian or CCFinderX (`ccfx`).

## `security-scanning`

SpotBugs with Find Security Bugs, or PMD with `category/java/security.xml`; semgrep failing on findings (CodeQL warns).

## `dependency-management`

Maven: `--strict-checksums` (in `.mvn/maven.config` or a CI command). Gradle: a committed
`gradle/verification-metadata.xml` or `gradle.lockfile`.

## `dependency-audit`

OWASP dependency-check: `dependency-check:check`, the Maven plugin bound, `dependencyCheckAnalyze` (the Gradle plugin
adds no task to `check`), its CLI or its action.

## `committed-artifacts`

`*.class`, Maven's `target/`, Gradle's `build/` and `.gradle/`.

## `vcs-ignore`

Maven's `target/` or Gradle's `build/`.
