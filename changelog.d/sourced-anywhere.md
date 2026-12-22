- **`if [ -f env.sh ]; then . ./env.sh; fi`:** a file sourced anywhere in a script, inside an `if` or a loop too,
  may set any variable, so `"$CC"` after it is no longer called set by nothing; `cp a .` sources nothing. One reading
  of the parsed script decides it everywhere ([#825](https://github.com/found-empty/emptyproof/issues/825)).
