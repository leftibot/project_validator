- **Content checks by item** ([#939](https://github.com/cpp-best-practices/project_validator/issues/939)): strict
  mode, data-wellformed, schema-validation and dependency-updates give each script, file or manifest its own cause.
  A script that stops on failure but lacks the rest of strict mode, or a manifest updated without a cooldown, now
  counts as core-only beside a failing one, where before it filled whole. Score version 23.
