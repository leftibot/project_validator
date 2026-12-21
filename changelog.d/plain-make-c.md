- **Plain Make builds C and C++** ([#470](https://github.com/found-empty/emptyproof/issues/470),
  [#482](https://github.com/found-empty/emptyproof/issues/482)): a hand-written makefile that compiles
  C or C++ is the code's build system, and the options it passes the compiler count for the compiler checks: its
  `CFLAGS`, `CXXFLAGS`, `CPPFLAGS` and `LDFLAGS` however they are set, a target's own, and those of the compiler
  commands its recipes run, each in the builds its conditionals hold in (`policy/make.toml`). `make test` (or `check`,
  or any goal of a makefile kept with the tests) runs the tests when its recipe runs a test script or a program named
  for tests; a test script CI runs itself (Stockfish's `tests/signature.sh`) runs them too. A project built only by
  its makefile is no longer asked to ignore `build/`, and GCC's old `-W` in a build file is `-Wextra`.
