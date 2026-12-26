- **C# and F# compiler-warnings by the rules' core:** a CI build keeping the compiler's default warnings (no
  `<WarningLevel>` below 4 for C#, 3 for F#; lowered fails, naming the file). `AnalysisMode` with `Nullable`, and
  `<WarnOn>`, are the rest. `EnforceCodeStyleInBuild` counts for `code-formatting` instead
  ([#870](https://github.com/found-empty/emptyproof/issues/870)).
