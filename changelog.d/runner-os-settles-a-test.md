- **A test on `$RUNNER_OS` follows the job's runner.** A branch for another OS
  (`if [ "$RUNNER_OS" == "macOS" ]`) no longer counts for the job: its compiler and commands are that OS's alone
  ([#766](https://github.com/found-empty/emptyproof/issues/766)).
