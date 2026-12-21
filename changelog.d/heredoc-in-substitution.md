- **Here-documents in `$( … )`** ([#680](https://github.com/found-empty/emptyproof/issues/680)): a
  here-document inside a command substitution is read as one, so a quote or parenthesis in its body no longer leaves
  the step read in part; any quoted word after `<<` is a delimiter.
