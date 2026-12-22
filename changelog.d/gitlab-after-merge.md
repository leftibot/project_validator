- **GitLab jobs limited to the default branch, named refs, tags or a schedule:** `rules` on the branch, `only:` refs
  and the pipeline's `workflow: rules:` are read as rules on the source are, so such a job runs after merge
  ([#807](https://github.com/found-empty/emptyproof/issues/807)).
