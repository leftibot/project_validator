- **A CMake file or `cmake -P` script nested too deeply to evaluate:** no longer crashes a script's expansion; a limit
  hit reads the project in part, so it is noted, as autotools' are, and a script read in part stays unknown
  ([#852](https://github.com/found-empty/emptyproof/issues/852)).
