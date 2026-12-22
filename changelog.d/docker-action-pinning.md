- **`docker://` pinning** ([#891](https://github.com/found-empty/emptyproof/issues/891)): a `docker://` step with
  no tag or `:latest` fails, as a base image does; a warning that holds an abbreviated SHA says "not pinned to a full
  commit SHA". A `docker://` step is pinned by a digest: its failure or warning says so, with its own hint.
