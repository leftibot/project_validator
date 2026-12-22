- **`make CC=gcc` and `echo foo=bar`:** the variables a script sets are read from its parsed commands, so a command's
  arguments no longer mark `CC` or `foo` as set; arithmetic (`(( n = 1 ))`) now does
  ([#831](https://github.com/found-empty/emptyproof/issues/831)).
