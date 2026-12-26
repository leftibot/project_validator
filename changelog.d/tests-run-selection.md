- **Test selection:** a test filter the validator cannot read (`pytest -k 'not slow'`, `go test -run 'A.*/b'`) is
  UNKNOWN for `tests-run`, as it may select no test; a run of every test beside it settles it. A test file no run
  selects, when every run names paths (`pytest tests/a`), fails `tests-run`, naming it; a path or unittest
  pattern not read (`pytest "$SUITE"`) leaves that UNKNOWN, and with `--allow-unknown` the file fails
  ([#889](https://github.com/found-empty/emptyproof/issues/889)).
