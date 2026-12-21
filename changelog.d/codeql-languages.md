- **CodeQL counts for the languages it is told to analyse**
  ([#733](https://github.com/found-empty/emptyproof/issues/733)): `security-scanning` counted CodeQL
  for every language it can read. It now reads the `languages` input of `github/codeql-action/init`: a language not
  named there is not scanned, and the result says what the step names. With no input CodeQL detects the languages,
  as before; a value the files do not settle leaves the other languages unknown.
