- **A command substitution follows its branch.** The commands of `X=$(tool)` in a branch a settled test rules out
  (`if [ -n "$NEVER_SET" ]`, another OS's `$RUNNER_OS` branch) were still read as the job's
  ([#776](https://github.com/found-empty/emptyproof/issues/776)).
