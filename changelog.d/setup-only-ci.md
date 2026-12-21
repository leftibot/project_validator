- **A workflow of setup steps only is no CI**
  ([#584](https://github.com/found-empty/emptyproof/issues/584)): ci-present also counts setting a
  toolchain up (`actions/setup-python`, any `*/setup-*` action, caches, artifacts), looking at the runner (`ls`,
  `env`, `pwd`, `uname`) and asking a program its version (`python --version`) as steps that build, test and check
  nothing, so a workflow of only these fails as a placeholder. Any other step makes it CI. The steps are listed in
  `policy/placeholders.toml`'s `[ci]`.
