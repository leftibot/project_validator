- **A local script is named only for code it would check:** where CI ran a linter whose settings left a language
  out, `compiler-warnings` also said the linter "runs only from the lint script" and advised running that script in
  CI, though the script would check none of that code either. A local run is now named only where it reaches the
  code, a unit of another language is no longer told of the language left out, and a local run that checks nothing
  is no longer reported as a run of CI's
  ([#751](https://github.com/found-empty/emptyproof/issues/751)).
