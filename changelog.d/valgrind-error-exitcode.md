- **valgrind without `--error-exitcode`:** it exits with the program's own status, so memory errors cannot fail CI;
  such a run only reports and no longer counts as memcheck ([#820](https://github.com/found-empty/emptyproof/issues/820)).
