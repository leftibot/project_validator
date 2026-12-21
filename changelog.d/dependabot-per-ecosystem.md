- **Dependency updates count for what they update**
  ([#581](https://github.com/found-empty/emptyproof/issues/581),
  [#618](https://github.com/found-empty/emptyproof/issues/618),
  [#623](https://github.com/found-empty/emptyproof/issues/623)): `dependency-updates` judges each unit's
  dependencies by the package managers that declare them, and the versioned references CI and pre-commit reuse (GitHub
  actions, composite actions, CircleCI orbs, GitLab components and includes, Azure repository resources and tasks,
  pre-commit hooks, and container images in CI, Dockerfiles and Compose files), each by the updaters that handle it
  (policy table `dependency_updates.toml`). A Dependabot entry counts only for its ecosystem in its directories,
  Renovate only for the managers its configuration leaves on, Scala Steward for Maven, pre-commit.ci for the hooks;
  the finding names how to update what is not. CI that reuses nothing versioned is no longer asked for
  `github-actions`. It is a question (`--answers`) and a policy now, and an unreadable Dependabot file is unknown.
