- **Suppressions in configuration:** a rule switched off for some paths (ruff and flake8 `per-file-ignores`, ESLint
  `overrides`, a `.clang-tidy` in a subfolder, cargo-mutants `exclude_globs`) with no reason beside it breaches its
  tool's check where it covers product code, as an inline one does: the check FAILs naming the entry, and the files
  it covers lose their lines rather than the tool's strength; one covering tests alone weighs on the strength. Rules wrong for test code, off only for tests, stay free
  ([#876](https://github.com/found-empty/emptyproof/issues/876)).
