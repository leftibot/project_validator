- **Code no CI build compiles** ([#717](https://github.com/found-empty/emptyproof/issues/717)):
  `compiler-warnings` and `warnings-as-errors` fail for a product source file that no CMake target lists, or whose
  targets are all behind an option no CI configure turns on or in a CMake project no CI job configures, naming each
  file and why. Where a target's sources are not all read (a globbed list, a variable nothing read sets), whether
  such a file is compiled is unknown: an error unless `--allow-unknown`. A file another build file names or a
  source includes, and a second build system, leave the result as it was.
