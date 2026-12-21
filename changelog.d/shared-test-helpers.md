- **Shared test helpers** ([#539](https://github.com/found-empty/emptyproof/issues/539)): 87 copied
  helpers give way to `tests/support.py`'s `ci`, `run_check`, `project_facts`, `github_action`, `workflow_steps` and
  `LayoutTestCase`; a test fails when three test modules define the same function.
