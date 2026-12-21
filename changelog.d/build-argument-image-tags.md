- **Base image tags from build arguments:** an `ARG` with no default fills nothing into a `FROM` line, so
  `FROM node:${NODE_MAJOR_VERSION}` is shown as written, "(its tag is a build argument)", and fails
  `action-pinning` as an image with no tag does. It was printed with an empty tag, and an undeclared `${VERSION}`
  tag counted as a version tag ([#753](https://github.com/found-empty/emptyproof/issues/753)).
