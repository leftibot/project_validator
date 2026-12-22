- **Lighter CI for documentation changes** ([#542](https://github.com/found-empty/emptyproof/issues/542)):
  the corpus, mutation testing, fuzzing and browser jobs skip pull requests that change only files they never read;
  any doubt runs them all, a final `required` job fails unless every job that had to run passed, and a release runs
  the full CI on its tag. One composite action sets up Python and CI's tools.
