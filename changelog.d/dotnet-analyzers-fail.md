- **.NET analyzers that only warn** ([#964](https://github.com/found-empty/emptyproof/issues/964)): an analyzer
  package (Roslynator, SonarAnalyzer, StyleCop.Analyzers, Meziantou.Analyzer) or `EnforceCodeStyleInBuild` counts as a
  check only when its build can fail on it. That means warnings as errors, or its own rules as errors
  (`-warnaserror:RCS1001`, `<WarningsAsErrors>`), for the projects it reaches; or its rules, its category or every
  diagnostic at `error` in an `.editorconfig` above those projects. Otherwise its run cannot fail CI.
