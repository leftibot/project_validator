- **Azure, CircleCI, Cirrus, Travis and AppVeyor trigger filters:** a job they limit to named branches, tags, a
  schedule or a manual start runs after merge or by hand; a condition the checkout cannot settle is required before
  merge. Travis's and AppVeyor's `branches: only:` keep pull requests into those branches, so they still run before
  merge. The default branch's name is not known: it may be any name a condition gives (`branch = master`), and the
  change's branch any other (`branch =~ ^feature`). A GitLab `/regex/` ref that may take a work branch (`/^feature/`)
  runs before merge ([#806](https://github.com/found-empty/emptyproof/issues/806)).
