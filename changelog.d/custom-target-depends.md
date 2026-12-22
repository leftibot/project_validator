- **`add_custom_target(check DEPENDS app COMMAND pytest tests)`:** its dependencies end at the next keyword, so
  `pytest` and `tests` are no targets it builds first ([#847](https://github.com/found-empty/emptyproof/issues/847)).
