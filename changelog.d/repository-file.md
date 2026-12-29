- **`.emptyproof.toml`**: the project names its auxiliary code and test data, exact paths with reasons, no
  wildcards. The report, the ledger and the score list every entry, and `--auxiliary`, `--primary` and `--exclude`
  are marked as given on the command line; `--compare` refuses runs whose lists differ. The `results` JSON format is
  now version 4 (the score's `scope`).
