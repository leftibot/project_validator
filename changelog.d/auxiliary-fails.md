- **Auxiliary code's FAIL is a FAIL** ([#934](https://github.com/cpp-best-practices/project_validator/issues/934)):
  tests, the documentation site and `--auxiliary` code are no longer shown as warnings; they weigh half in the score,
  and a unit of tests or templates is auxiliary as a whole. `--require-tier core` decides the exit (`--strict`,
  `--require`, a failing check) by product code alone and is recorded with the score. `policy/score.toml` `[tiers]`
  lists the checks auxiliary code is asked. Score version 17.
