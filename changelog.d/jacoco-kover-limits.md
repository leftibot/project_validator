- **JaCoCo and Kover limits** ([#919](https://github.com/found-empty/emptyproof/issues/919)): JaCoCo's
  check and `jacocoTestCoverageVerification`, and Kover's verify, are read as runs, and the limits in the POM or Gradle
  script as their thresholds: a branch limit gates branch coverage, any other line coverage. A check
  switched off (`haltOnFailure`, `skip`, `isFailOnViolation = false`, `warningInsteadOfFailure`) gates nothing.
