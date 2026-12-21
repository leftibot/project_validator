- **CodeQL autobuild and its languages:** `autobuild` is read as building only the compiled languages its job
  analyses: those its `init` step names (`languages`), or those the project has when it names none. A JavaScript
  analysis in a project with a `Makefile` was read as running `make`, and what that ran counted for the job
  ([#747](https://github.com/found-empty/emptyproof/issues/747)).
