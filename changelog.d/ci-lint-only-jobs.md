- **Jobs that only lint the CI configuration:** a job that runs only actionlint, zizmor or another linter of the
  CI configuration builds none of the project, so it is no platform the project is built on. It was counted as a
  build with the runner's default compiler
  ([#745](https://github.com/found-empty/emptyproof/issues/745)).
