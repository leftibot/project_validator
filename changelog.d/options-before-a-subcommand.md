- **`cargo --verbose fmt src/lib.rs`:** an option before the subcommand takes the next word only when it takes a value,
  so the paths after the subcommand are read; cargo's and go's such options are listed in
  policy/command_lines.toml's `global_valued_options` ([#829](https://github.com/found-empty/emptyproof/issues/829)).
