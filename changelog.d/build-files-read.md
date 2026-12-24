- **Build files a build reads:** a build tool CI runs credits the build files it reads, not every file of their names:
  the one where it runs or above it, or in a folder it is given; a workspace's members' too (Cargo, Maven). An image
  build reads its `-f` Dockerfile (`Dockerfile.dev` too), else its context's. A program validating a manifest or
  lock file (`cargo`, `npm`) validates the one it reads, for schema-validation too
  ([#866](https://github.com/found-empty/emptyproof/issues/866)).
