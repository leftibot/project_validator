- **tsc strictness:** a `tsc` or `vitest --typecheck` run below a strict `tsconfig.json` (`cd lib && tsc`) is
  strict, as its reach already followed the nearest `tsconfig.json`; a nearer one decides
  ([#903](https://github.com/found-empty/emptyproof/issues/903)).
