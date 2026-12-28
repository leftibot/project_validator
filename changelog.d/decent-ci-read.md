- **decent_ci read** ([#779](https://github.com/found-empty/emptyproof/issues/779)): each `compilers` entry of its
  files is a job on the OS its file names, running CMake, CTest, lcov, cppcheck or a custom check's commands, each
  line in its own `sh -c`. Tests it lets fail (`test_warn_limit`) warn.
