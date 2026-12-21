- **Test idioms are free in tests** ([#558](https://github.com/found-empty/emptyproof/issues/558)):
  rules `policy/test_idioms.toml` lists as wrong for test code (ruff and flake8 `S101`, `S105`, `S106`, `S311`, ruff
  `PLR2004`, pylint `protected-access`, `redefined-outer-name`, ESLint `no-unused-expressions`,
  `max-nested-callbacks`, clippy `unwrap_used`, `expect_used`, `panic`) cost no strength when a per-file entry turns
  them off only for test files (`"tests/*" = ["S101"]`); other rules in the entry still count. A comment turning off
  only such rules in a test file (`# noqa: S101`) needs no reason and costs nothing. For product code they count as
  before. Score version 14.
