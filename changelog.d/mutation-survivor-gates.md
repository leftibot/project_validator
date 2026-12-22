- **Mutation runs must fail on survivors** ([#556](https://github.com/found-empty/emptyproof/issues/556)):
  `mutation-testing` counts a run only when something fails CI on surviving mutants: Stryker's `thresholds.break`,
  PIT's `mutationThreshold`, Infection's minimum MSI, gremlins' efficacy threshold, cargo-mutants' and mutant's exit
  status, mutmut 2 where pinned, or a check of `mutmut results` or Muter's report in the job. A run that only reports
  survivors fails, even on a schedule, with a recipe per tool. A `|| true` in a scheduled job, or inside `$(…)`, now
  masks the command too. Pins in `requirements*.in` and pyproject.toml dependencies are read.
