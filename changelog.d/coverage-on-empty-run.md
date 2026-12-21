- **A coverage plugin or launcher on a test run that checks nothing earns nothing**
  ([#575](https://github.com/found-empty/emptyproof/issues/575)): a test or coverage run is judged on
  the paths its test runner is given, also when a launcher runs it (`python -m pytest`, `coverage run -m pytest`,
  `uv run pytest`) or a plugin rides on it (pytest-cov on `pytest --cov`); the launcher no longer counts as a step
  that makes those paths. So `pytest --cov --cov-fail-under=80 gone/`, `python -m pytest gone/` and `coverage run -m
  pytest gone/` earn neither tests-run nor coverage, and the coverage finding now says which tool checks nothing, and
  why.
  tox's `changedir` (`change_dir`) is now read, so an environment's commands run where it says: pytest's own
  `plugins` environment runs `pytest --cov=. simple_integration.py` in `testing/plugins_integration`.
