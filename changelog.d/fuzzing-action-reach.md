- **Fuzzing actions:** a ClusterFuzzLite or CIFuzz step counts for `fuzz-testing` only for the languages its
  `language` input names (default `c++`) and only where it can fail CI; one with `continue-on-error` or run only by
  hand is named as not failing CI. A schedule still counts fully
  ([#890](https://github.com/found-empty/emptyproof/issues/890)).
