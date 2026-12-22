- **Changelog fragments** ([#540](https://github.com/found-empty/emptyproof/issues/540)): each change
  adds its entry as a file of `changelog.d/`, and the release assembles them into its CHANGELOG.md section
  (`python -m tests.changelog assemble <version>`); CI fails a pull request that changes the package without one,
  unless it is labelled `no-changelog`. The policy tables are the TOML files found in `project_validator/policy/`,
  no longer listed in the code, and each opens with a comment that says what it holds.
