- **CodeQL autobuild with no build to find:** for a compiled language its job analyses with none of the builds
  CodeQL looks for where the step runs (the root, or its `working-directory`), what `autobuild` builds is unknown,
  in that language, as the rule says. It was read as building nothing
  ([#754](https://github.com/found-empty/emptyproof/issues/754)).
