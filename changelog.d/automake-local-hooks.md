- **Automake's hooks:** `make check` runs Makefile.am's `all-local` and `check-local`, a bare `make` its `all-local`,
  and each standard target its own `-local` and `-hook` targets, so tests a `check-local` runs count
  ([#924](https://github.com/found-empty/emptyproof/issues/924)).
