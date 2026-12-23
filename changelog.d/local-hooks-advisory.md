- **A pre-commit hook no CI runs:** it no longer counts as a gate for `secret-scanning`, `ci-lint` and
  `file-soundness` where CI exists but does not run pre-commit; it runs only on developers' machines
  ([#809](https://github.com/found-empty/emptyproof/issues/809)).
