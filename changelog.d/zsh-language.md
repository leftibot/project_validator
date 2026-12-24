- **zsh is a language of its own** ([#881](https://github.com/found-empty/emptyproof/issues/881)): `.zsh`,
  `.zsh-theme`, `.zunit` and scripts run by zsh are Zsh, not Shell. shellcheck cannot read zsh, so Zsh is not asked
  `static-analysis` or `warnings-as-errors` (docs/rules.md section 8); zunit tests, shfmt and strict mode are. Score
  version 26.
