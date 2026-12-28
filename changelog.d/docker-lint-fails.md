- **Dockerfile warnings-as-errors:** checkov, KICS and `trivy config --exit-code 1` count as the linter failing on
  any finding, as hadolint and `docker build --check` do; KICS's `--ignore-on-exit results` and the checkov and KICS
  actions' `soft_fail` and `ignore_on_exit` inputs make a run report only
  ([#906](https://github.com/found-empty/emptyproof/issues/906)).
