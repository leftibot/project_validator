- **function-limits names the rule a project turned off**
  ([#596](https://github.com/found-empty/emptyproof/issues/596)): a linter's function length rule that
  the settings turn off (sinatra's `.rubocop.yml` disabling `Metrics/MethodLength`, SwiftLint's `disabled_rules`)
  still fails, but the finding names the file and setting and asks to turn the rule back on, with a limit, instead
  of suggesting another tool beside it.
