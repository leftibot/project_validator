- **One project file per `tsc` run:** a run reads the project file `-p` or `-b` names, else the nearest
  `tsconfig.json`, with the `files`, `include` and `exclude` it inherits through local `extends` (`${configDir}`
  included). Every `tsconfig*.json` of a folder was read as one, so a project with a file per part was told its runs
  reach almost nothing, or that their settings leave them nothing to check
  ([#755](https://github.com/found-empty/emptyproof/issues/755)).
