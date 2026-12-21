- **Suppressions counted once** ([#932](https://github.com/found-empty/emptyproof/issues/932), closes
  [#875](https://github.com/found-empty/emptyproof/issues/875)): a suppression that breaches its check
  zeroes its file's lines and costs the tool no strength; only allowed ones lower strength (0.005 per thousand
  lines). A FAIL keeps the lines where every requirement holds at once: a file both breaching and not compiled is lost
  once. Score version 19.
