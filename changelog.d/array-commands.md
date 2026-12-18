- **Commands held in arrays:** a command run as `"${cmd[@]}"` after `cmd=(ctest -C Release)` is read as its
  words, as one held in a scalar is; an array nothing sets is unknown. `X+=b` appends
  ([#768](https://github.com/cpp-best-practices/project_validator/issues/768)).
