- **Python compiler-warnings by the rules' core:** a CI test run keeping Python's default warnings is the core and
  `-X dev` the rest, no longer `-W error`; `-W ignore`, `-p no:warnings` or a bare `ignore` filter lowers them. In
  `warnings-as-errors`, one category made errors warns, and `addopts`, `--pythonwarnings` and `error` anywhere in
  `filterwarnings` count ([#872](https://github.com/found-empty/emptyproof/issues/872)).
