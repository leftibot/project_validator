- **ThreadSanitizer** ([#660](https://github.com/found-empty/emptyproof/issues/660)): C and C++ TSan
  and MSan runs count for `sanitizers` (alone, WARN), and units whose build files show threads
  (`find_package(Threads)`, `-pthread`, Meson's `dependency('threads')`, Bazel `linkopts`) need TSan beside ASan and
  UBSan. Rust crates using threading or async runtimes or `unsafe` get a "You could also use" note for nightly TSan.
