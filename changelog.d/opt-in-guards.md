- **Opt-in and environment guards** ([#589](https://github.com/found-empty/emptyproof/issues/589)):
  SimpleCov behind `if ENV["COVERAGE"]` counts only where CI sets that variable (or the CI provider documents it in
  every job, like `CI`), UNKNOWN where the job doesn't settle it; `[workspace.lints]` counts only in crates that set
  `lints.workspace = true`.
