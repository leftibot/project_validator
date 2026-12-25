- **Every rule off for some paths:** switching every rule off for some paths in configuration (ruff `ALL` in
  `per-file-ignores`, `-*` in a subfolder's `.clang-tidy`) keeps them out of the tool's reach, as an exclusion does:
  the check FAILs naming them, with a reason or without, and the tool's strength is untouched
  ([#962](https://github.com/found-empty/emptyproof/issues/962)).
