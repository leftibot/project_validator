- **Unused code removed** ([#915](https://github.com/found-empty/emptyproof/issues/915)): the shells' `compiler-warnings`
  practices (the check judges strict mode), so the "compiler-warnings" question no longer answers shellcheck or
  PSScriptAnalyzer for shells; and `Ecosystem.default_build_system`, a Rust constant, a fuzzing helper and a repeated
  `except` nothing used.
