# Scala

Learn more: [Scala](https://www.scala-lang.org/).

Recognised by `.scala` sources and sbt (`*.sbt`), Mill (`build.mill`, `build.sc`) or scala-cli (`project.scala`); `.sc`
scripts count in a Scala project.

Each task of a command counts, however it is run: `sbt coverage test coverageReport`, `sbt "; core/test;
Test/scalafmtCheck"` (scopes and cross-building `+` are dropped), `mill __.fix --check + __.compile` (the selector's
last segment is the task), `scala-cli test .`.

## `tests-run`

munit, ScalaTest, specs2, utest, ZIO Test or ScalaCheck suites under `src/test/scala` (Mill's `test/src`), run by `sbt
test` (`testOnly`, `testQuick`), `mill __.test` or `scala-cli test`.

## `coverage`

scoverage (statements and branches): `sbt coverage test coverageReport` (or `coverageAggregate`), or Mill's
`__.scoverage.xmlReport` (`htmlReport`, `consoleReport`). sbt-jacoco (`sbt jacoco`) counts lines and branches.

Thresholds: sbt-scoverage's minimums (`coverageMinimumStmtTotal`, `coverageMinimumBranchTotal`, their `PerPackage` and
`PerFile` forms, the legacy `coverageMinimum`) in an `.sbt` file, with `coverageFailOnMinimum := true`: without it, the
report fails nothing.

## `platform-matrix`

The toolchains are JDK versions (as for [JVM](jvm.md#platform-matrix); coursier's `jvm` input too) and the Scala
versions a job switches to (`sbt ++3.3.5 test`, `scala-cli --scala 3.3.5`, a `scala-version` input) or cross-builds
(`sbt +test` with `crossScalaVersions`, Mill's `Cross[Module]`). A job naming both runs each Scala version on each JDK.

## `compiler-warnings`

The core is `-deprecation`, `-feature` and `-unchecked`; the rest `-Xlint` (Scala 2) or `-Wunused` / `-Wall` (Scala 3)
([#871](https://github.com/found-empty/emptyproof/issues/871)). They count in `scalacOptions` (scala-cli's `//> using
options`), or by sbt-tpolecat, which sets them all (also bundled by sbt-typelevel and sbt-http4s-org).

## `warnings-as-errors`

`-Werror` or `-Xfatal-warnings` in `scalacOptions`; sbt-tpolecat's CI mode (`SBT_TPOLECAT_CI=true`, or
`tpolecatDefaultOptionsMode := CiMode`); or sbt-typelevel built on GitHub Actions, unless `tlFatalWarnings := false`.

## `code-formatting`

scalafmt with a `.scalafmt.conf` naming its version: `sbt scalafmtCheckAll` (`scalafmtCheck`, `scalafmtSbtCheck`),
`scalafmt --check` (`--test`, `--list`), Mill's `__.checkFormat` or `scala-cli fmt --check`.

## `static-analysis`

scalafix with rules in `.scalafix.conf`: `sbt "scalafixAll --check"` or Mill's `__.fix --check`.

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `security-scanning`

semgrep failing on findings.

## `dependency-audit`

sbt-dependency-check (`sbt dependencyCheck`, `dependencyCheckAggregate`), snyk or GitLab Dependency Scanning.

## `committed-artifacts`

sbt's `target/`, Mill's `out/`, scala-cli's `.scala-build/`.

## `vcs-ignore`

`target/`, `out/` or `.scala-build/`.

## `function-limits`

lizard.

## Not judged

Hardening, build types, extensions, sanitizers, type checking, fuzzing and mutation testing; `dependency-management`
(sbt, Mill and scala-cli lock nothing).
