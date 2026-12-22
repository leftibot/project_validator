- **An interpreter's option value as its script:** `bash -o pipefail tests/run.sh`, `python3 -W error tests/t.py` and
  `perl -I lib t/a.t` run the script, not the option's value ([#837](https://github.com/found-empty/emptyproof/issues/837)).
