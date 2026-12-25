- **Linters in fix mode:** a linter fixing what nothing keeps warns: ruff (notebooks too, and `fix = true` in its
  settings), ESLint, Standard, oxlint, Biome, Deno and xo, and RuboCop's and Standard's autocorrect, which merging with
  their formatter had dropped. Fixes a hook, a `git diff --exit-code`, a pushed commit or ruff's
  `--exit-non-zero-on-fix` keeps count in full; `ruff check --fix-only` warns, as it fails on nothing it leaves;
  `swiftlint --fix` counts only when kept ([#880](https://github.com/found-empty/emptyproof/issues/880)).
