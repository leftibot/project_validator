- **A flag before a path no longer hides it**
  ([#574](https://github.com/found-empty/emptyproof/issues/574)): the word after an option is taken
  as that option's value only when the program takes one there, as the policy table `inert_commands.toml`'s
  `valued_options` lists them for shellcheck, shfmt, fprettify, ruff, mypy and pytest. So `shellcheck -x /dev/null`,
  `ruff check --fix nothing/` and `pytest --cov-branch gone/` check nothing, like their plain forms. For mypy,
  fprettify and shellcheck, whose parsers take an unambiguous prefix of a long option, a prefix of a valued option
  takes the value too (`mypy --config ./mypy.ini`). A program not listed reads as before.
