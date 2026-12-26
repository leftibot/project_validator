# Rust

Learn more: [Rust](https://www.rust-lang.org/).

Recognised by `.rs` sources and `Cargo.toml`. A `+toolchain` and global options before a cargo subcommand are fine
for every cargo run read: build, test, coverage, fuzz, fmt, deny, clippy and Miri (`cargo +nightly --locked miri test`,
`cargo --config ci.toml llvm-cov`; [#901](https://github.com/found-empty/emptyproof/issues/901)).

## `tests-run`

`#[test]` functions (`#[tokio::test]`, `#[wasm_bindgen_test]`) run by `cargo test`, nextest, llvm-cov, tarpaulin or
`wasm-pack test`. A PyO3 crate with no Rust tests is tested by the Python tests that import its module.

## `fuzz-testing`

cargo-fuzz or AFL.rs targets (`fuzz_target!`, `afl::fuzz!`) run by `cargo fuzz run <target>` or `cargo afl fuzz`.
Property-based: proptest, quickcheck. A committed `fuzz/corpus/<target>/`, a corpus directory the run is given, or one
restored by `actions/cache` is a kept corpus; without one, WARN.

## `coverage`

cargo-llvm-cov, cargo-tarpaulin or grcov with `--branch`. Bonus: MC/DC (`cargo llvm-cov --mcdc`, or
`-Zcoverage-options=mcdc` in RUSTFLAGS).
Thresholds: cargo-llvm-cov's `--fail-under-lines` and `--fail-under-regions`; cargo-tarpaulin's `--fail-under`, or
`fail-under` in the configuration it reads (`--config`, else `tarpaulin.toml` or `.tarpaulin.toml` in the
project's root: beside `--manifest-path`, the `--root`, or where it runs; none with `--ignore-config`), on line coverage.

## `platform-matrix`

The toolchains are Rust toolchains; a job naming none uses the channel `rust-toolchain.toml` (or `rust-toolchain`) pins,
else the runner's.

## `ci-build-types`

The debug and release profiles.

## `sanitizers`

Miri (`cargo +nightly miri test`) passes; a nightly sanitizer alone (`RUSTFLAGS=-Zsanitizer=address`, or `rustflags`
in `.cargo/config.toml`) is the core, WARN. Each counts for the packages its test run reaches (`-p one`,
`cd one && ...`); Cargo configuration counts for every package below it (#902). Build-time code is
skipped, named: build scripts (`build.rs`, or `package.build`), `proc-macro = true` crates, and the in-repo crates only
those use (or used only as build-dependencies).

ThreadSanitizer is nightly only, so it is a "You could also use" note, unscored: shown when `Cargo.toml` depends on
rayon, tokio, async-std or crossbeam, or the product code has `unsafe`, and no CI command uses `-Zsanitizer=thread`
(the list is `policy/could_also_use.toml`).

## `compiler-warnings`

The core is rustc's default warnings, not lowered: CI compiles with cargo (`build`, `check`, `test`, `clippy`, ...),
and nothing reaching the package lowers them (`#![allow(warnings)]`, `[lints.rust] warnings = "allow"`, `-A
warnings` or `--cap-lints allow` in rustflags or on the command; not in rustdoc's flags, and `--cap-lints warn` keeps
them). Lowered, the check fails naming the file. The rest is an
allow-by-default lint group turned on (`rust_2018_idioms = "warn"`, `#![warn(rust_2018_idioms)]`, `-W
rust-2018-idioms`; the groups are in `policy/warning_cores.toml`)
([#869](https://github.com/found-empty/emptyproof/issues/869)). clippy is `static-analysis`, warnings denied
`warnings-as-errors`. A later flag undoing an earlier one (`-W rust-2018-idioms -A rust-2018-idioms`) counts as not
enforced. A package's `[lints]` (inherited `[workspace.lints]` too) and its crate roots' `#![warn(...)]` count for
that package; `.cargo/config.toml` for every package below it (docs/reading.md, "Where a build applies a setting").
The same holds for `warnings-as-errors`.

Each `unsafe` block, fn, impl, trait and extern block in product code is a suppression of the compiler's checks
([#661](https://github.com/found-empty/emptyproof/issues/661)): without a reason it fails the check,
naming file and line. The reason is a `// SAFETY:` comment on its line, the lines above it or above the statement
holding it (a multi-line `let`, a method chain; as clippy reads it; attributes between are fine) or inside the block;
for a fn or trait also a doc comment's `# Safety` section. A clippy run before merge with
`clippy::undocumented_unsafe_blocks` denied meets it for the files it reaches. The lint is denied by its level in the
file's own package (its `[lints]`, inherited `[workspace.lints]` too, or its crate root's attribute), by `-D` on that
run, or warned with `-D warnings` on it. Another crate's level or another run's flag excuses nothing
([#900](https://github.com/found-empty/emptyproof/issues/900)). The report lists each with its reason.

An `#[allow]` naming no `clippy::` lint (`#[allow(dead_code)]`) silences rustc, not clippy: it weakens rustc and is
listed under rustc wherever the code is built, a clippy run or not. rustc has no table in `policy/diagnostics.toml`,
so each of its lints finds bugs ([#898](https://github.com/found-empty/emptyproof/issues/898)).

## `warnings-as-errors`

`RUSTFLAGS="-D warnings"`, `cargo clippy -- -D warnings`, `[lints.rust] warnings = "deny"` or `#![deny(warnings)]`;
or clippy's lints made errors, `-D clippy::all` (`[lints.clippy] all = "deny"`). `-D warnings` in `RUSTDOCFLAGS` does
not count.

## `hardening`

`overflow-checks` in release builds. A manifest's `[profile.release]` counts for the packages at and below it (Cargo reads
profiles from the workspace root).

## `mutation-testing`

cargo-mutants (`cargo mutants`; `.cargo/mutants.toml`); it fails on a missed mutant, `--check` (build only) is no run.
Changes only: `--in-diff changes.diff`.

## `code-formatting`

`cargo fmt --check`, `rustfmt --check`, or `actions-rust-lang/rustfmt`; `rustfmt.toml` or `.rustfmt.toml`.

## `function-limits`

lizard.

## `static-analysis`

`cargo clippy` or a clippy action; lints in `clippy.toml` or Cargo.toml's `[lints.clippy]`.
`[workspace.lints]` counts only in the crates that set `lints.workspace = true`, here and for every check. A package's
`[lints.clippy]` configures only that package, the root's too; `clippy.toml` counts by its path.

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `security-scanning`

`unsafe_code` forbidden in every crate CI builds (each crate's `[lints.rust]`, inherited `[workspace.lints.rust]` or
crate attribute), or build-wide (Cargo's `rustflags` or the command line); semgrep failing on findings (CodeQL
warns). A root package's own `[lints]` cover only that crate.

## `dependency-management`

A binary crate (`src/main.rs`, `src/bin/`, or a `[[bin]]` target) commits `Cargo.lock`; a library need not. A
workspace's `Cargo.lock` locks every member.

## `dependency-audit`

`cargo audit` (or `rustsec/audit-check`, `actions-rust-lang/audit`), or `cargo deny check` with its advisories check (or
`EmbarkStudios/cargo-deny-action`).

## `license`

`[package] license` in `Cargo.toml`.

## `committed-artifacts`

A top-level `target/`.

## `vcs-ignore`

`/target`.
