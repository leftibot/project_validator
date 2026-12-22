- **`/usr/bin/make check` and `make -j check`:** make is read whatever path names it; options that take a value
  (`-o gen.h`, `-I include`) take it, and `-j` and `-l` take the next word only when it is a number. Local make
  targets and just recipes use the same reader ([#848](https://github.com/found-empty/emptyproof/issues/848)).
