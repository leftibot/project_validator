- **Same output every run** ([#613](https://github.com/found-empty/emptyproof/issues/613)): the text,
  console and HTML reports no longer print timings, the time of the run or the project's absolute path, and the
  variables a shell step sets come in name order in `--facts` and the HTML report, so two runs of one commit print the
  same bytes.
