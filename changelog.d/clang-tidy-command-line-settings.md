- **clang-tidy settings on its command line:** `-checks=` and `--config=` count as a `.clang-tidy`'s: the checks they
  turn off are recorded, and a `readability-function-size` threshold they give limits function length
  ([#792](https://github.com/cpp-best-practices/project_validator/issues/792)).
