- **The repository file's `[vendored]` table** ([#874](https://github.com/found-empty/emptyproof/issues/874)):
  `.project_validator.toml` now reads `[vendored]` (path = upstream), as docs/rules.md shows. Its paths are read as
  vendored code, as a vendored directory is (not judged; their licence files show), `dependency-management` counts
  them as committed third-party code, and the report, the ledger and the score's scope list them. A path named in two
  tables is refused.
