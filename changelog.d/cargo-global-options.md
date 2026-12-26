- **cargo's global options hide no run:** `cargo --locked test`, `cargo --config ci.toml llvm-cov`,
  `cargo +nightly --locked fuzz run`, `cargo -q fmt --check`, `cargo --frozen deny check` and `cargo --locked miri
  test` are test, coverage, fuzz, formatting, audit and Miri runs; a build's `--release` is read after them too
  ([#901](https://github.com/found-empty/emptyproof/issues/901)).
