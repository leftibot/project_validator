- **File checkers are tools** ([#616](https://github.com/found-empty/emptyproof/issues/616)): ClamAV,
  YARA and the decoders `file-soundness` accepts are claimed by their command, not by a word in CI text; the kinds of
  file they check are in `policy/file_soundness.toml`. A run that cannot fail CI is named, not counted, and an unread
  command that may check them makes the answer unknown.
