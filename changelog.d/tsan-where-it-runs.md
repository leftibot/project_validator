- **TSan asked only where it can run** ([#709](https://github.com/found-empty/emptyproof/issues/709)):
  a thread marker under a condition (`-pthread` in `if(EMSCRIPTEN)`, `find_package(Threads)` in `if(MSVC)`) asks for
  ThreadSanitizer only where a toolchain it applies to can run it.
