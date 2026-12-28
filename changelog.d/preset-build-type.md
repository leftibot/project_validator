- **A preset's build type:** a cmake configure with `--preset` and no `-DCMAKE_BUILD_TYPE` builds the type the
  project's CMakePresets.json gives that preset; one it does not define makes `ci-build-types` UNKNOWN unless
  `--allow-unknown`, instead of saying no build type is specified
  ([#767](https://github.com/found-empty/emptyproof/issues/767)).
