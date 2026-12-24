- **.NET settings that turn analyzers off, in every shared MSBuild file** ([#910](https://github.com/found-empty/emptyproof/issues/910)):
  `RunAnalyzers`, `EnableNETAnalyzers` or `AnalysisMode` set off in `Directory.Build.targets` or
  `Directory.Packages.props` now turn the analyzers off for the projects below, as in `Directory.Build.props`. One list
  of MSBuild's shared files decides both what their settings reach and what they cancel.
