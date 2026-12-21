- **super-linter and MegaLinter credit a linter only for the languages it reads**
  ([#565](https://github.com/found-empty/emptyproof/issues/565)): each linter runs over the files of
  its kind, as the new policy table `linter_files.toml` gives them from MegaLinter's descriptors and super-linter's
  file list, less what `FILTER_REGEX_INCLUDE`, `FILTER_REGEX_EXCLUDE` and MegaLinter's per-linter filters leave out.
  A run counts only for the languages of the files it reads: MegaLinter's C++ clang-format no longer fills a C slot,
  and neither does a pre-commit hook whose `files:` select only C++. A filter that leaves a linter no file makes it
  check nothing, and one that is no regular expression makes what the runner runs unknown.
