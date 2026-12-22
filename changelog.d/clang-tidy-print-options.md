- **clang-tidy's print options:** `clang-tidy --list-checks` is no run of clang-tidy: it prints the enabled checks
  and analyses no file, as `--dump-config`, `--explain-config` and `--verify-config` do. A tool named with its
  version (`clang-tidy-22`) is read as the tool
  ([#782](https://github.com/found-empty/emptyproof/issues/782)).
