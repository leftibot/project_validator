- **A linter that cannot fail CI:** `compiler-warnings` names biome lint, oxlint or deno lint run with `|| true` as
  it names eslint, instead of "no JavaScript linters found"
  ([#795](https://github.com/found-empty/emptyproof/issues/795)).
