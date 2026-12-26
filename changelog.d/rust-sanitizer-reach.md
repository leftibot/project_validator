- **Rust sanitizers:** `-Zsanitizer=address` alone is WARN, the core; Miri is the rest. `rustflags` in
  `.cargo/config.toml` counts, and `cargo miri test -p one` counts only for package `one`
  ([#902](https://github.com/found-empty/emptyproof/issues/902)).
