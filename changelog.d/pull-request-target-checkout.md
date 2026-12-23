- **A `pull_request_target` job that does not check out the pull request's code:** it cannot fail the change, so it
  gets no gate credit, as the rules say; `actions/checkout` with the head sha, head ref or a pull request ref, or a
  `git fetch` of one, or `gh pr checkout`, still counts ([#805](https://github.com/found-empty/emptyproof/issues/805)).
