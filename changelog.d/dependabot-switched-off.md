- **Dependabot switched off** ([#867](https://github.com/found-empty/emptyproof/issues/867)): an entry with
  `open-pull-requests-limit: 0`, or an `ignore` of every dependency (`dependency-name: "*"` at every version and update
  type), updates nothing, so `dependency-updates` fails and names the setting.
