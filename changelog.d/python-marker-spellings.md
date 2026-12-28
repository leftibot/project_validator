- **Python suppressions:** `# NOQA` in any case, a whole file's `# ruff: noqa` or `# flake8: noqa`, pylint's
  `disable-next=` and `disable = a, b`, and mutmut's `# pragma: no cover, no mutate` are read as suppressions
  ([#904](https://github.com/found-empty/emptyproof/issues/904)).
