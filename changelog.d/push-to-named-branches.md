- **Pushes limited to named branches:** a `push` trigger whose `branches` are all written without a pattern
  (`[master, develop, clang-format]`) runs after merge. One name that is no default or release branch made the
  whole list count as a push to any branch, so a formatter run there was credited before merge
  ([#765](https://github.com/found-empty/emptyproof/issues/765)).
