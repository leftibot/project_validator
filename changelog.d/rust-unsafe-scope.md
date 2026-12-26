- **`undocumented_unsafe_blocks` counts in its own crate:** a crate's level for it, or a clippy run's flag, no longer
  excuses unreasoned `unsafe` in other crates; it counts in the package the setting reaches and the files that run
  covers ([#900](https://github.com/found-empty/emptyproof/issues/900)).
