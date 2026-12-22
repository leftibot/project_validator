- **A formatter's diff is no check** ([#905](https://github.com/found-empty/emptyproof/issues/905)): `black --diff`,
  `nbqa black --diff`, `gersemi --diff` and fprettify's `--diff` and `--stdout` exit 0 on unformatted code, so they
  no longer count as checking the formatting. fprettify has no check mode: it counts when the job fails on
  `git diff --exit-code` after it rewrites the files.
