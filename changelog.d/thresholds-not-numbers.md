- **Thresholds that are not numbers** ([#812](https://github.com/found-empty/emptyproof/issues/812)): a
  coverage threshold or function length limit that is not a number (`$MIN`, a bare `--fail-under`) is unknown, as a
  mutation break threshold already was, instead of counting as a gate. One parser reads all three.
  A JaCoCo or Kover switch set to a property (`<skip>${skipCoverage}</skip>`) is unknown too.
