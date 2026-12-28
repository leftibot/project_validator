- **`cargo -C`** ([#967](https://github.com/found-empty/emptyproof/issues/967)): `cargo -C sub test` runs in `sub/`,
  as `cd sub && cargo test` does, so its run reaches the packages there, not the whole workspace.
