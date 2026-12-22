- **A job in a `container:`:** the variables it does not set are not known unset for Ruby and nox guards either, as
  they already were not for shell tests: the image may set any. One helper decides it for both
  ([#830](https://github.com/found-empty/emptyproof/issues/830)).
