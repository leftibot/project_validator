- **A step not read in late CI** ([#973](https://github.com/found-empty/emptyproof/issues/973)): a command not read
  in a workflow that runs only after merge, on a schedule or by hand (`run: $CMD`) may build or test, so ci-present is
  unknown there instead of failing the CI as a placeholder, as before merge. Score version 80.
