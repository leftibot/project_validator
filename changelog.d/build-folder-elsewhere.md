- **Build folders outside the workspace:** `ctest` or `cmake --build . --target test` run in a build folder the job
  configures from the project (`cmake -S . -B /tmp/build`, or `cmake "$GITHUB_WORKSPACE"` run there) count, as they
  do in `build/` ([#770](https://github.com/cpp-best-practices/project_validator/issues/770)).
