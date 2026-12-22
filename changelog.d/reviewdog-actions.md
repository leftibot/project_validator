- **reviewdog actions** ([#564](https://github.com/found-empty/emptyproof/issues/564)): each
  `reviewdog/action-*` of a linter the validator knows (eslint, golangci-lint, rubocop, hadolint, actionlint,
  shellcheck, flake8, black, markdownlint, tflint, staticcheck, brakeman, reek) runs that linter with its inputs, as
  the policy table `reviewdog.toml` says. It is a gate only when `fail_level` (or the older `fail_on_error`) makes it
  fail, and not when its `fail_level` is above the `level` it reports at; otherwise it only reports.
  `reviewdog/action-shellcheck` is no longer read as shellcheck failing on every finding.
  `reviewdog/action-suggester` with a `fail_level` makes an earlier formatter's rewrite in its job a check, as
  `git diff --exit-code` does (usethis and dplyr run `air format .` before it).
