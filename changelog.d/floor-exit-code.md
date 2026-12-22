- **A missed score floor exits 3** ([#555](https://github.com/found-empty/emptyproof/issues/555)):
  `--require` and `--min-completeness` exit 3 when missed, even when a check also fails, so a CI gate on a floor can
  pass a run whose checks still fail (`|| [ $? -eq 1 ]`). The help and the message name the compared figure: the
  score without extra credit, not the count of gates.
