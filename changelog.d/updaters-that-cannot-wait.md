- **Updaters that cannot wait:** pre-commit.ci's autoupdate and the Scala Steward action adopt releases at once, so
  `dependency-updates` warns as for any updater without a cooldown; they passed before
  ([#888](https://github.com/found-empty/emptyproof/issues/888)).
