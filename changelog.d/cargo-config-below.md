- **Cargo configuration below the root** ([#968](https://github.com/found-empty/emptyproof/issues/968)): a
  `.cargo/config.toml` in any folder (`one/.cargo/config.toml`) is read. As Cargo reads it, it counts for the
  packages below that folder when CI compiles with cargo there or below (`cd one && cargo build`), not for a run from
  the root.
