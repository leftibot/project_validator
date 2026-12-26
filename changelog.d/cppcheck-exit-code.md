- **cppcheck needs a non-zero `--error-exitcode` to gate:** without one it exits 0 on findings, so a run, a
  `CMAKE_<LANG>_CPPCHECK` value or `deep5050/cppcheck-action` without it cannot fail CI. Score version 55
  ([#781](https://github.com/found-empty/emptyproof/issues/781)).
