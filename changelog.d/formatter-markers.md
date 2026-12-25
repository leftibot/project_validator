- **Formatter markers:** a formatter's `off` never turned back on (black's and ruff's `# fmt: off`,
  `clang-format off`), or Rust's `#![rustfmt::skip]`, covers the rest of the file and needs a reason beside it, else it
  breaches `code-formatting`; a region turned back on, or one statement or item, needs none
  ([#883](https://github.com/found-empty/emptyproof/issues/883)).
