- **fuzz-testing fails without a fuzz target** ([#886](https://github.com/found-empty/emptyproof/issues/886)):
  property-based tests alone, or a fuzzer CI runs with no target read, warned; the core is that CI runs the fuzz
  targets (docs/rules.md section 2), so both fail. Targets that may exist unread stay UNKNOWN. Score version 29.
