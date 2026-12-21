- **Runs that check nothing, and jscpd that cannot fail**
  ([#476](https://github.com/found-empty/emptyproof/issues/476),
  [#477](https://github.com/found-empty/emptyproof/issues/477)): a test or coverage run given only paths
  that are neither in the repository nor made by an earlier step of its job (`dotnet test missing.csproj`, `pytest
  build/tests` with nothing making `build/`, `kcov out/ build/run_tests`) checks nothing, and one given a path whose
  existence can't be known (a variable, a glob no file matches) is unknown. SwiftLint whose `disabled_rules` names
  every default rule (listed for SwiftLint 0.65.1 in `policy/swiftlint_rules.toml`) checks nothing. A blanket
  `dotnet_analyzer_diagnostic.severity = none` in an `.editorconfig` in scope leaves AnalysisMode in place but not
  enforced; `category-Security` turned off leaves the .NET security analyzers nothing to check, and another category
  is said beside AnalysisMode. Score version 13: jscpd with no threshold, exit code or other gate exits 0 whatever it
  finds, so copy-paste detection by it is a warning; `--threshold` on its command line and package.json's `jscpd` key
  are read.
