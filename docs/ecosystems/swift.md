# Swift

Learn more: [Swift](https://www.swift.org/).

Recognised by `.swift` sources, SwiftPM (`Package.swift`), Xcode projects, or Bazel `swift_test` rules (read as for
[C++](cpp.md#build-systems)). `Package.swift` and Xcode build settings and schemes are read.

## `tests-run`

`XCTestCase` classes or Swift Testing `@Test` functions, run by `swift test` or `xcodebuild test`.

## `fuzz-testing`

libFuzzer targets (`@_cdecl("LLVMFuzzerTestOneInput")`, built with `-sanitize=fuzzer`), run as a product under `.build/`
with a libFuzzer option (`.build/debug/AppFuzz -max_total_time=30`). Property-based: SwiftCheck. A committed corpus
directory the run is given, or one restored by `actions/cache`, is a kept corpus; without one, WARN.

## `coverage`

Regions (Swift measures no branches): `swift test --enable-code-coverage`, or `xcodebuild test` with
`-enableCodeCoverage YES` or a scheme or test plan with coverage on.

## `platform-matrix`

The toolchains are Swift or Xcode versions.

## `ci-build-types`

SwiftPM's `-c release` or its debug default, or xcodebuild's `-configuration`.

## `sanitizers`

`swift test --sanitize=address` (or `thread`, `undefined`), or xcodebuild's `-enableAddressSanitizer YES` or
`-enableThreadSanitizer YES`.

## `compiler-warnings`

SwiftLint running, and complete concurrency checking: Swift 6 language mode, `-strict-concurrency=complete`,
`StrictConcurrency`, or Xcode's `SWIFT_STRICT_CONCURRENCY = complete`.

## `warnings-as-errors`

`-warnings-as-errors`, SwiftPM's `treatAllWarnings(as: .error)`, or Xcode's `SWIFT_TREAT_WARNINGS_AS_ERRORS = YES`.

## `hardening`

No build uses `-Ounchecked` or unchecked exclusivity.

## `mutation-testing`

Muter (`muter`; `muter.conf.yml`). Muter exits 0 whatever survives, so it counts only with a check of its report in
the same job: `muter --format json --output muter.json`, then a command reading `muter.json` (or `muter` piped into
one) that fails on survivors.

## `code-formatting`

`swift format lint --strict` (`swift-format lint -s`; plain `lint` only warns) or `swiftformat --lint`.

## `security-scanning`

semgrep failing on findings (CodeQL warns).

## `function-limits`

lizard, or SwiftLint's `function_body_length` (on by default).

## `static-analysis`

SwiftLint (`swiftlint`; `--fix` only when its fixes fail the job or land, as it fails on nothing else), or its
build tool plugin when CI builds the package. A `disabled_rules` list naming every rule is not detected.

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `dependency-management`

An application (an Xcode project, or a package with an executable) commits `Package.resolved`.

## `dependency-audit`

osv-scanner, `trivy fs` or `snyk test` only.

## `committed-artifacts`

`.build/`, `xcuserdata/` and `DerivedData/`.

## `vcs-ignore`

SwiftPM's `.build/`, or Xcode's `xcuserdata/` or `DerivedData/`.
