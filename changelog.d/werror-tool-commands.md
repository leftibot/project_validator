- **A compiler flag on another tool's command line** ([#958](https://github.com/found-empty/emptyproof/issues/958)):
  `-Werror` and warning flags given to a formatter, analyzer or type checker (`clang-format --dry-run -Werror`,
  `clang-tidy main.c -- -Werror`, `shellcheck -Werror`) no longer count as the compiler's; each command is judged on
  its own. The build a launcher runs (`scan-build make CFLAGS=-Werror`) still does.
