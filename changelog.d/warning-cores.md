- **compiler-warnings without the core fail:** each language's core is in `policy/warning_cores.toml` (`-Wall`,
  MSVC `/W4`, `go vet`, ...). The rest alone (`-Wextra -Wshadow`, GHC `-Wcompat`) is FAIL, where it was WARN, on
  the new cause `no-core` (results format 11)
  ([#868](https://github.com/found-empty/emptyproof/issues/868)).
