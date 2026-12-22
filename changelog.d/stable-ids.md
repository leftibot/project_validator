- **Stable ids and structured details** ([#550](https://github.com/found-empty/emptyproof/issues/550),
  [#549](https://github.com/found-empty/emptyproof/issues/549)): the `results` JSON format is now version
  2. Each check, place and next step has an `id` (`check-coverage`, `check-coverage--cpp--root`,
  `step-coverage--cpp--root`), each slot of the score names its `place`, and each detail is an object with its `text`
  and the `file` and `line` it is about, given where the detail is written (null for advice and anything about no one
  file); the HTML report and the Markdown link that file at the commit. The HTML report and the Markdown use the same
  ids as their anchors: a matrix cell points at its place's row, a language's view is `language-cpp` or
  `language-csharp`, and the report is titled by the repository's name (`DaveGamble/cJSON`). Auxiliary code is said
  once, in its place's label: no detail repeats that its failure is a warning.
