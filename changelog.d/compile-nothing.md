- **Compiler flags in a command that compiles nothing earn nothing**
  ([#576](https://github.com/found-empty/emptyproof/issues/576)): a command whose options only print
  (`cmake -Werror --version`), or a C or C++ compile line whose inputs are all `/dev/null` or files neither in the
  repository nor made by an earlier step of its job (`g++ -fsanitize=address,undefined /dev/null`), is left out of
  the CI text the warnings, warnings-as-errors and sanitizer checks read. The same flags on a real compile line still
  count.
