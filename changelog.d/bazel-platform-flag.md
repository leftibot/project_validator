- **Bazel's platform configs from the command line:** `--enable_platform_specific_config` given on the command line,
  not only in `.bazelrc`, applies the host's `build:linux` lines, and `--noenable_platform_specific_config` there turns
  them off. Score version 63 ([#916](https://github.com/found-empty/emptyproof/issues/916)).
