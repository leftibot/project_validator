- **Committed third-party code keeps the units' places** ([#911](https://github.com/found-empty/emptyproof/issues/911)):
  `dependency-management` judged every unit, then replaced their places with one project-wide warning when vendored
  code was found. Each unit now keeps its place, and the committed code warns in a "vendored code" place at the root.
  Score version 25.
