- **A dependency built from source no longer hides the warning flags**
  ([#726](https://github.com/found-empty/emptyproof/issues/726)): a CMake target that lists only files
  outside the project's own code (a fetched dependency's sources, the build directory, vendored code) compiles none
  of the project, so a setting need not reach it. It was taken to compile every file below its directory.
