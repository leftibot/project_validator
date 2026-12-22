- **Version prints beside a real run:** a tool CI runs on the code is no longer also said to "check nothing" for a
  `--version` step, where its run cannot fail CI (`|| true`, after merge): the line about that run says what is the
  matter ([#769](https://github.com/found-empty/emptyproof/issues/769)).
