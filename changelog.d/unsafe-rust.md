- **Unsafe Rust** ([#661](https://github.com/found-empty/emptyproof/issues/661)): each `unsafe` block,
  fn, impl, trait and extern block in product code is a suppression; one without a reason (a `// SAFETY:` comment, or
  a doc comment's `# Safety` section for a fn or trait) fails `compiler-warnings`, naming file and line, unless clippy
  runs before merge with `undocumented_unsafe_blocks` denied. The report lists every suppression by its reason,
  identical reasons grouped.
