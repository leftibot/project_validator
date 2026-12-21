- **A language that declares no dependencies has none to audit**
  ([#722](https://github.com/found-empty/emptyproof/issues/722)): one PHP, Ruby or JavaScript script
  with no manifest failed `dependency-audit` and made `vcs-ignore` ask for `vendor/`, the installed gems or
  `node_modules/`. `dependency-audit` now skips such a language, and a manager's install folder is asked for only
  where its manifest is.
