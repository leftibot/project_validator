- **A tested status whose failure only fails the script:** `if ! git diff --exit-code; then echo …; exit 1; fi` (or
  an `else` that exits non-zero) can fail CI, as `git diff --exit-code || exit 1` can
  ([#808](https://github.com/found-empty/emptyproof/issues/808)).
