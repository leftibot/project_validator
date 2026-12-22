- **A fix-and-commit job counts only where the fix lands or its failure fails the job**
  ([#728](https://github.com/found-empty/emptyproof/issues/728)): `code-formatting` counted any commit
  step in the job, and read `DoozyX/clang-format-lint-action` as a check whatever its `inplace` input. A commit step
  whose push cannot work on a pull request now passes with a line saying the fixes do not land; a commit never
  pushed, a separate pull request, or a push that cannot fail the job fails as a rewrite nothing enforces.
