- **Shell functions where they are called:** a function's commands are judged where it is called, with the call's
  place, operator and `set -e`, including functions from a sourced script, and from an earlier item of a GitLab,
  Travis or AppVeyor job that runs its items in one shell. A function nothing calls or names runs nothing. The shell's
  `command` builtin runs the program it names
  ([#804](https://github.com/found-empty/emptyproof/issues/804)).
