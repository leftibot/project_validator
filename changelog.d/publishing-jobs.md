- **A job that only publishes what another job built is no build platform**
  ([#724](https://github.com/found-empty/emptyproof/issues/724)): a job that downloads an artifact and
  runs only `find`, `cp` and `gh release` was listed by `platform-matrix` as a build with the runner's default
  compiler.
