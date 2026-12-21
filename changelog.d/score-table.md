- **Every check scored once, by kind** ([#933](https://github.com/cpp-best-practices/project_validator/issues/933)):
  `policy/score.toml` `[scored]` names each check `full` or `penalty`. A penalty check that finds defects fills the
  share of its items without one (files, or CI configurations) instead of nothing. `status-badges` is no longer a
  check: the README's badges are shown in "About the project". Score version 20.
