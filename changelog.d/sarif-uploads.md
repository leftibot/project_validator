- **Scanners that only upload SARIF** ([#562](https://github.com/found-empty/emptyproof/issues/562)):
  CodeQL, DevSkim, semgrep or trivy exiting 0 on findings warn when a pull request run uploads their SARIF to GitHub
  code scanning, whose check fails only on new alerts; uploaded only after merge or not at all, and GitLab SAST, they
  are report-only (FAIL). `semgrep ci`, `--error` and trivy's `--exit-code 1` stay gates (trivy in `static-analysis`
  too); hints suggest `semgrep ci`.
