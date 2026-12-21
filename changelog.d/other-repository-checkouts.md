- **Another repository's checkout:** A command a GitHub job runs where another repository is checked out (the
  workspace root after `actions/checkout` with a `repository:` named in full and no `path:`, or its `path:` folder)
  runs outside the project: it is not read from the project's files and checks none of its code. A make target there
  was looked up in the project's makefile, and a tool there counted as checking the project
  ([#742](https://github.com/found-empty/emptyproof/issues/742)).
