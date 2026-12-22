- **`CFLAGS = -O2<TAB># add -Werror later`:** a makefile comment starts at any `#` no backslash escapes, not only
  after a space, so `-Werror` in it is no flag; a recipe keeps its `#` for the shell
  ([#851](https://github.com/found-empty/emptyproof/issues/851)).
