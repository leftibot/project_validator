- **Gates that hold** ([#487](https://github.com/found-empty/emptyproof/issues/487),
  [#477](https://github.com/found-empty/emptyproof/issues/477)): Read the Docs runs the commands of each
  build step's `build: jobs:`, and a `build: jobs: build: html:` of the project's own replaces its HTML build, so
  click's `sphinx-build -W` treats the site's warnings as errors. Differential ShellCheck fails only on the findings a
  change adds, so it no longer counts as shellcheck failing on every finding: warnings as errors is in place but not
  enforced (`policy/inert_commands.toml`'s `new_findings_only`). An `.editorconfig` that sets
  `dotnet_analyzer_diagnostic.severity = none` cancels `EnforceCodeStyleInBuild` too, as it does `AnalysisMode`.
