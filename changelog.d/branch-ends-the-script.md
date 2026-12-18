- **The last command of a branch:** without `set -e`, the last command of an `if` or `case` branch that ends the
  script can fail CI, as the script's last command can
  ([#775](https://github.com/cpp-best-practices/project_validator/issues/775)).
