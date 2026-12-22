- **A run that would not count before merge does not warn as a late one**
  ([#730](https://github.com/found-empty/emptyproof/issues/730)): a formatter that only rewrote files
  after merge was judged as a late check, a warning, or said to reach none of the code. It fails as before merge, as
  a rewrite nothing enforces; so does a function-length tool run after merge with no limit.
