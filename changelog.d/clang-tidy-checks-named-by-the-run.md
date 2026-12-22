- **clang-tidy checks named by the run:** a clang-tidy run that gives `-checks=`, `--config=` or `--config-file=`,
  itself or in a `CMAKE_<LANG>_CLANG_TIDY` value, has its checks defined: it is no longer said to run only its
  defaults ([#780](https://github.com/found-empty/emptyproof/issues/780)).
