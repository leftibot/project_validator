- **Renamed to emptyproof** ([#956](https://github.com/found-empty/emptyproof/issues/956)): the package, the Python
  module, the command and the configuration file are `emptyproof`, `python -m emptyproof` and `.emptyproof.toml`.
  There's no alias: `project_validator` and the deprecated `project-validator` command are gone. An old
  `.project_validator.toml` is a usage error that says to rename it. The corpus cache variable is `EMPTYPROOF_CORPUS`.
