- **Settings on some targets** ([#938](https://github.com/cpp-best-practices/project_validator/issues/938)): a
  setting the build applies to some targets (warning flags, warnings as errors, an analyzer set as a target property
  or package) counts for the files those targets compile; the lines of files a target compiles without it are absent,
  naming them, where before the unit failed whole. Score version 22.
