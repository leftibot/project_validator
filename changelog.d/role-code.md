- **Each role judged as section 3 says:** tests and named code beside product code, and a unit of named code alone,
  are judged in auxiliary places of their own; a documentation site's own code (MkDocs hooks, Sphinx extensions,
  VitePress themes, Jekyll plugins) is auxiliary, with `tests-run` and `coverage` shown as SKIP; tests in `examples/`
  are tests. The failsafe turns auxiliary code at a third of its unit's code lines, or data at a third of its data
  files, back into product, and the report says so. A glob's braces are its alternatives (`*.{mjs,cjs}`). Score
  version 52; the answers format, version 2, gains `apart`
  ([#714](https://github.com/found-empty/emptyproof/issues/714)).
