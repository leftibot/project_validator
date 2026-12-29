- **Bazel's host config in place:** with `--enable_platform_specific_config`, the host's config is expanded where
  the flag is, as Bazel does, so a later rc option still wins over it. What follows `--` is the program's arguments,
  never Bazel's options ([#927](https://github.com/found-empty/emptyproof/issues/927)).
