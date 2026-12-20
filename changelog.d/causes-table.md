- **Causes from one table** ([#931](https://github.com/cpp-best-practices/project_validator/issues/931)): every rung
  and reason a result falls short of the bar is a row of `policy/causes.toml` with its status and value; a WARN names
  its causes, and the ledger books lines by them (`absent` replaces `failing`; `core-only`, `line-coverage`,
  `labelled-pr`, `weaker-tool`, ... replace `rest`, `lines`, `label`, `weaker`, `warning`). Without CI the local
  checks run by hand: their gates FAIL (the entry level of upstream
  [#384](https://github.com/cpp-best-practices/project_validator/issues/384) is dropped). `migration-safety` fails
  when nothing checks migrations. A passing gate whose strongest tool is below half strength warns, turned down.
  Results format 10, score version 18.
