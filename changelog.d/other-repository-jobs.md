- **Jobs that check out only other repositories:** a GitHub job whose every `actions/checkout` names another
  repository has none of the project's sources, so it is no platform the project is built on. It was counted as a
  build with the runner's default compiler
  ([#746](https://github.com/found-empty/emptyproof/issues/746)).
