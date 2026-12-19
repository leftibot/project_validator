- **In place means passing** ([#935](https://github.com/cpp-best-practices/project_validator/issues/935)): the
  summary counts the slots that pass, and `--require` goes by each slot's status, so a check the score leaves out
  (`large-files`, `status-badges`) can be required too. `--only` and `--skip` are recorded with the score as lists
  given on the command line, and `--compare` refuses runs that judged other checks instead of raising. Results format
  version 9.
