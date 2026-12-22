- **CTest's memory-check dashboards count as Valgrind runs**
  ([#732](https://github.com/found-empty/emptyproof/issues/732)): `ctest -D ExperimentalMemCheck` and
  its Nightly, Continuous, `Purify` and `MemoryCheck` forms run the step `ctest -T memcheck` runs. `sanitizers`
  read only the `-T` form and said no sanitizer was found.
