- **Fuzzing from a kept corpus** ([#557](https://github.com/found-empty/emptyproof/issues/557)):
  `fuzz-testing` passes only when the corpus is kept (committed seeds the run is given, a corpus restored between runs)
  or fuzzing is continuous (ClusterFuzzLite batch mode, OSS-Fuzz shown by its badge); fuzz targets alone warn, as the
  corpus starts empty on each run. Details show each run's fuzzing time. A libFuzzer run given a committed corpus
  directory is no longer read as missing its code.
