- **UNKNOWN replaces ERROR** ([#929](https://github.com/cpp-best-practices/project_validator/issues/929)): an answer
  that depends on something not read is `UNKNOWN`, in every output and the JSON schema, and ranks below FAIL. One
  rule for every check:
  - a defect the repository shows (a breaching suppression, a file no CI build compiles, code no run reaches) is FAIL
    whatever else is unknown;
  - a job, command or matrix not read lifts a failure or rest warning it could make good to UNKNOWN: a placeholder CI
    beside an unread step no longer passes;
  - a setting not read lowers a pass or warning resting on it to UNKNOWN.

  Score version 15, results format version 8.
