- **ruff's pre-commit hooks and notebooks** ([#908](https://github.com/found-empty/emptyproof/issues/908)): the
  `ruff`, `ruff-check` and `ruff-format` hooks now lint and format Jupyter notebooks, as they do from ruff-pre-commit
  v0.6.0; an older `rev:` reads none. A hook's own `types`, `types_or` or `exclude_types` decide when set.
