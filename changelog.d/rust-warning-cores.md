- **Rust's compiler-warnings by the rules' core:** rustc's default warnings, not lowered (`#![allow(warnings)]`,
  `warnings = "allow"`, `-A warnings`, `--cap-lints allow` fail, naming the file), and an allow-by-default lint group as
  the rest. clippy is `static-analysis` only, and `-D clippy::all` denies warnings
  ([#869](https://github.com/found-empty/emptyproof/issues/869)).
