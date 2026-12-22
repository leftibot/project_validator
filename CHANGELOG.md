# Changelog

Each release's changes. The validator is at 0.x: what a release promises is in the README's
[Stability](README.md#stability) section. A JSON format or the score whose version changes says so here.

Changes not yet released are in [changelog.d/](changelog.d/README.md), one file each, until the release adds them here.

## 0.1.0

The first release.

- **What it does:** it validates a project's build, CI and tooling against best practices. It recognises the
  project's languages, formats, build systems and units, reads its CI (GitHub Actions, GitLab CI, Azure Pipelines,
  CircleCI, Cirrus CI and more) and what each job runs, and judges each language by its own ecosystem's tools. Each
  check reports PASS, WARN, FAIL, ERROR or SKIP; unknown answers are errors unless `--allow-unknown` is given. A
  command that names a tool but checks no code with it is no run of it: it earns nothing, and the check says the tool
  runs in CI but checks nothing, and why. That is a command that only prints the tool's version or help, or lists
  what it would do (`bats --version`, `pytest --collect-only`: `policy/inert_commands.toml`); a formatter, analyser
  or type checker given only paths that hold none of its languages' files (`shellcheck /dev/null`, `ruff check
  nothing/`, `prettier --check LICENSE.md`); and a Maven goal of a plugin no POM declares (`mvn jacoco:report`), or a
  Mix task of a package mix.exs doesn't list (`mix sobelow`). A tool a command only prints (`echo gitleaks`) is not
  run, and a setting in a comment or in dead code (`;; (setq byte-compile-error-on-warn t)`, Julia's `if false`) is
  not set. Tests are found in more of the ways projects run them: unittest modules of any name, QUnit, `bin/rails test`,
  `php artisan test`, `vp test`, dune's `runtest` rules, plain TAP scripts, `zig build` steps that run the tests, and
  Cake targets. The test files of examples and test data are fixtures: they count for no unit, unless CI runs a test
  runner where they are. A unit that takes all its code from elsewhere (a Polylith project's bricks) holds no code to
  test, and is skipped. A placeholder earns nothing either
  ([#480](https://github.com/found-empty/emptyproof/issues/480)): a Dependabot file with no `updates`, a
  license file that only names its license, a pin to a made-up SHA (`0000…`), a `.gitignore` of only comments, CI that
  only echoes and checks out, a CTest test that runs `true`, and GitHub's SECURITY.md template (its instructions on
  reporting, or its sample versions, left in) count as none, and say why. A step that can't fail CI is read the same way
  by every check that credits it: in place but not enforced, half the gate, naming why. That is a step whose exit status
  is thrown away (`|| true`, `|| echo ok`) or a tool's flag that never fails (`pylint --exit-zero`, `tfsec --soft-fail`,
  `hadolint --no-fail`, `trivy --exit-code 0`); compiler warnings, warnings as errors, secret scanning, copy-paste
  detection and CI linting gave such a step full credit before. Writing a baseline (`phpstan --generate-baseline`)
  checks nothing. A test run that selects no test is no test run, nor is the coverage it measures: a skip flag (`mvn test
  -DskipTests`, `go test -run '^$'`), or a filter no test's name matches (`phpunit --filter NoSuchTest`, `cargo test
  no_such_test`, `dotnet test --filter NoSuchTest`, `pytest -k no_such_test`). A threshold past any real value is no
  threshold (`policy/thresholds.toml`): a function length limit of 1000 lines or more (`lizard --length 100000`,
  RuboCop's `Max`, SwiftLint's `function_body_length`, detekt's `LongMethod`, golangci-lint's `funlen`, clang-tidy's
  `readability-function-size`) is in place but not enforced, and a coverage floor of 0 (`--fail-under=0`,
  `--fail-under-lines 0`, Vitest's thresholds turned off) gates nothing, each naming the setting. Settings that leave a
  tool nothing to check make its run check nothing, and say which: an ignore that covers every file (`.prettierignore`
  holding `*`, `ruff --exclude '*.py'`, RuboCop's `Exclude: ['**/*']`, JuliaFormatter's `ignore = ["*"]`, a jscpd
  `ignore` of `**/*`) and a configuration that turns every rule off (`.ocamlformat`'s `disable = true`, golangci-lint's
  `linters: default: none`, SwiftLint's `only_rules: []`, `cppcheck --suppress='*'`, a `.luarc.json` that turns
  diagnostics off). A later flag that undoes an earlier one wins, as the tool reads it: `cargo clippy -- -D warnings -A
  warnings` and `-W clippy::pedantic -A clippy::pedantic` are in place but not enforced, naming both flags, and `dart
  analyze --no-fatal-infos --fatal-infos` is fatal. MSBuild's `RunAnalyzers` or `EnableNETAnalyzers` false, or
  `AnalysisMode` None, in every C# project turns its analyzers off: the build runs none.
- **What it prints:** a console report, plain text, Markdown, HTML and JSON, a terminal UI (`--tui`), and the tooling
  score (`--score`, score version 12). "About the project" shows what is learned without being judged: the versions
  each language declares (`requires-python`, `rust-version`, the `go` directive, `engines`, the C and C++ standard,
  and the pins of `.python-version`, `rust-toolchain.toml` and `.nvmrc`) beside the versions CI tests; each
  language's lines by role and how much is generated; each package manager's direct dependencies, manifests and
  lockfiles, and the vendored code; the license files beside what the manifests declare, the sources' SPDX headers,
  and the licenses of vendored code; the repository's age, its last year's commits, authors and signed commits, and
  its version tags, how often they come and whether the manifests' version is the latest tag's; every tool CI runs, by
  what it does and at the version it is pinned at; the comments in the code that turn rules off, by whether the rules
  find bugs; the events CI runs on, whether pull requests from forks run it,
  and its jobs, OSes and architectures; where releases are published,
  by trusted publishing or with provenance, and any SBOM or attestation; and the docs generator, the changelog's
  latest entry, CONTRIBUTING, CODEOWNERS and the issue and pull request templates. Online (unless `--offline`), it
  shows what the source-control host says beyond its settings: GitHub's metadata (archived, a fork, visibility, topics,
  homepage, the licence it detects), activity (open issues and pull requests, stale pull requests, the median time to
  close and to merge), open Dependabot and code scanning alerts where the token can read them, private vulnerability
  reporting, the latest release, and CI on the default branch's latest commit. `--ask-services` adds what outside
  services say: the OpenSSF Scorecard score, and the latest version PyPI, crates.io and npm publish beside the
  manifest's.
- **Next steps** each say what to do, in the project's own words
  ([#484](https://github.com/found-empty/emptyproof/issues/484)): every result that does not pass gives
  its advice, a file a hint names is the project's own or a plain placeholder (`<your .asd file>`), a setting for a
  build system the project does not use is left out, an Eldev project is advised in Eldev, and the local rocks tree is
  asked for only in a rock. Gates a project already has are read in more of their forms
  ([#487](https://github.com/found-empty/emptyproof/issues/487)): maven-compiler-plugin's
  `failOnWarning`, `flutter analyze`'s fatal infos and warnings, and a licence declared in `DESCRIPTION` or `mix.exs`
  (with no license file, any root manifest's declaration warns, naming it); where CI calls remote workflows the
  validator did not read, the advice is to read them with `--fetch-remote` before adding anything.
- **The policy tables** behind the score and the unknowns are TOML files in `project_validator/policy/`: strength
  weights, each tool's key and blanket diagnostics with their reasons, the score's weights and priorities, and the
  actions known to run none of the project's code. Score version 6 counts ruff's linter and flake8 as one family for
  the extra credit, as the families table always meant; it had named ruff by a name no tool has. Score version 7
  weighs the comments in the code that turn rules off by the rules they name: a comment that turns off only lint
  rules that find no bugs costs nothing (the About section counts them), one that turns off a rule that finds bugs,
  or names none, costs, less with a reason but never nothing, and each rule's comments cost less than turning that
  rule off for their file, and less than turning it off everywhere. A slot is now filled as far as its strongest tool
  is strong, so these costs, and what a configuration turns off, show in the score rather than only below half
  strength. Every report, and the project reports' pages and preview, says where the points are lost: each slot's
  shortfall split by cause (gates that fail, answers not known, gates not enforced, tools that reach part of the code,
  tools weakened by what is turned off, and defects found), with what corrects each, and `score.losses` in the
  JSON. eslint, golangci-lint and RuboCop say which of
  their rules find bugs; a tool the diagnostics table doesn't name finds bugs with every rule. Score version 8 drops
  the levels ([#492](https://github.com/found-empty/emptyproof/issues/492)): one slot that failed held a
  project back a whole level, so nearly every project was at level 0, and a gap the validator got wrong was a cliff.
  The score is the percent, the points each step is worth and the gates in place (`87% · 41 of 47 gates in place`). A
  check's priority weighs its slots instead. Next steps come by their points alone. `--require CHECK[,CHECK...]`
  replaces `--min-level`: it fails the run unless every slot of those checks is in place. The score's JSON drops
  `level`, `level_name`, each cell's and next step's `level`, and `needed_for` and `completes`; `--compare` drops
  `level_delta`; the project reports drop the level column, chip and history. Score version 9 weighs the gates by how
  directly they find defects: CI, tests, static analysis, compiler warnings, warnings as errors and coverage weigh 2
  a slot; type checking, sanitizers, fuzzing, dependency audit and security scanning 1.5; formatting, VCS ignores
  and a licence, which find no defects, 0.5; every other check 1. The groups are named in `policy/score.toml`, so one
  weight rescales a group. A language with none of its unit's product lines (test data, vendored code) weighs the 10%
  floor, not a full slot: pandas' XML test fixtures outweighed all its Python. An auxiliary slot never weighs more
  than its language's slot would as the product.
  What is the project's own code is read more closely too: a binary file is no source whatever its suffix (a `.mts`
  video is no TypeScript), a build tool's generated wrapper (`mvnw`, `gradlew`) is no Shell of the project's, and a
  package of a native addon alone (one per platform) holds no JavaScript.
  Score version 10 fills an unknown gate with what the facts that were read earn: an action or workflow the
  validator can't read no longer zeroes the gates its readable runs half meet, so deleting it never raises the score
  ([#478](https://github.com/found-empty/emptyproof/issues/478)).
  Score version 11 weighs mutation testing 1.5 a slot, with the other gates that find what the tests miss.
  Score version 12 weighs each unit by its share of the project's product lines, at least the same 10% floor: a
  6-line helper script, a docs site or a folder of examples no longer weighs as much as the product, nor tops the next
  steps ([#483](https://github.com/found-empty/emptyproof/issues/483)). A Jekyll `_config.yml` with no
  page beside it (a theme alone, for GitHub's README rendering) is no documentation site.
- **CI read**: a `.travis.yml` that asks for a build environment Travis CI has retired (`dist: precise`, `trusty`
  or `xenial`, or macOS) is defunct, which a shallow checkout shows without its history, so its jobs leave
  platform-matrix; one that nothing settles either way is unknown
  ([#488](https://github.com/found-empty/emptyproof/issues/488)). sourcehut builds (`.build.yml`,
  `.builds/*.yml`) are read as CI: each manifest a job on its image, with its packages and tasks
  ([#472](https://github.com/found-empty/emptyproof/issues/472)). A job that only uses actions that run
  none of the project's code (`dessant/lock-threads`) is no platform; action-pinning counts the actions local composite
  actions use; a .NET `appsettings*.json` may hold comments; a `#!/usr/bin/with-contenv bash` script is shell; and
  Perl's compiler-warnings names the pragma each module lacks
  ([#489](https://github.com/found-empty/emptyproof/issues/489)).
- **More tools, task runners and CI services**
  ([#486](https://github.com/found-empty/emptyproof/issues/486)): standard, Vite+ (`vp check`,
  `vp lint`, `vp fmt`, `vp test`), Mago, Eldev and relint, `actions/dependency-review-action`, nox sessions, mise
  tasks, and Azure Pipelines away from the root. `bun run file.ts` runs a file, not a script, and a recipe's program
  in a directory a variable names (`$(HOME)/go/bin/x`) is no longer unknown.
- **Build files read**: YAML reads a tab as white space everywhere but in indentation, as YAML 1.2 does, so a tab
  after a value is no longer a parse error ([#474](https://github.com/found-empty/emptyproof/issues/474)).
  A data file that does not parse is a template, not malformed, when its name says so (`Dockerfile.template`) or a
  line opens a template block (`{% if %}`, `{{`)
  ([#473](https://github.com/found-empty/emptyproof/issues/473)).
  CMake evaluation no longer exhausts memory on curl: a value a loop sets again on each pass is one item, and one
  command's conditions are followed up to a bound, past which they are kept as not known and the file noted as read in
  part ([#469](https://github.com/found-empty/emptyproof/issues/469)).
  Autotools is a C and C++ build system: the warning flags and `-Werror` configure.ac and Makefile.am set count, per
  compiler where they say so, and `make check` runs the tests a Makefile.am names; make where only a Makefile.am is
  reads its rules instead of being unknown ([#470](https://github.com/found-empty/emptyproof/issues/470)).
  An executable CMake builds from test sources holds C and C++ tests, run by a custom target that runs it
  (pybind11's `cpptest`) or by CI running the built file (luanti's `./bin/luanti --run-unittests`)
  ([#482](https://github.com/found-empty/emptyproof/issues/482)).
  A shell script's variable is put in place where every assignment that reaches the command is known, along every
  path through the script, each value a command of its own (pi-hole's container runtime, docker or podman); `docker
  run` and `podman run` run their command in a container, whose directories may hold the project, so pi-hole's bats
  run in its test image counts ([#482](https://github.com/found-empty/emptyproof/issues/482)).
  Rust's `#[wasm_bindgen_test]` functions are tests, which `wasm-pack test` runs (ast-grep's crates/wasm), and
  `PyO3/maturin-action` runs `maturin build` rather than hiding what its job runs
  ([#482](https://github.com/found-empty/emptyproof/issues/482)). Code tested only through another
  language's tests counts as tested: a PyO3 crate, or a pybind11 or nanobind module, with no tests of its own is tested
  by the Python tests that import its module (ast-grep's crates/pyo3)
  ([#526](https://github.com/found-empty/emptyproof/pull/526)).
- **The JSON formats,** each at version 1: `results`, `map`, `facts`, `answers`, `checks` and `support-matrix`.
  Each has a JSON Schema (Draft 2020-12) in `project_validator/schemas`, as does the project reports'
  `data/latest.json`, now in the same envelope (`project-reports`, version 1) with its score's version as
  `score_version`.
- **Smaller fixes**: detekt run as `detekt-cli` counts as detekt running, and what its `--input` gives it is what it
  reaches; an assignment alone, `X=$(detekt-cli …)`, has detekt's exit status rather than the next line's
  ([#471](https://github.com/found-empty/emptyproof/issues/471)). A security policy's email address
  written out (`security [at] example [dot] com`, `security at example dot com`, `contact @ example com`) is a way to
  report.
- **Accessibility** ([#467](https://github.com/found-empty/emptyproof/issues/467)): the HTML report's and
  the site's light theme reaches 4.5:1 contrast for every text colour (a test checks `theme.css`), the matrix cells say
  their result to a screen reader, tables have captions and scoped headers, focus shows and motion can be reduced, a
  skip link leads to the results, the section on screen is `aria-current`, and no page scrolls sideways (the navigation
  wraps on a narrow screen); the browser page's folder picker is reached with the keyboard and its form follows the dark
  theme; the project reports' filters are toggle buttons in named groups. The console draws its bars with █ and ░ and
  writes each status's word when colour is off, and the TUI has a help screen (`?`). axe-core checks the page, the
  report in both themes and the site in every browser engine.
- **The command** is `project_validator`; `project-validator`, its old name, still runs for this release and says it
  is deprecated.
- **Unread CI steps** ([#478](https://github.com/found-empty/emptyproof/issues/478),
  [#486](https://github.com/found-empty/emptyproof/issues/486),
  [#489](https://github.com/found-empty/emptyproof/issues/489)): `lukka/run-cmake` and
  `actions-rs/cargo` are read as the commands they run; CIFuzz and ClusterFuzzLite are known fuzzing runs;
  `actions-rs/toolchain`, `pnpm/action-setup`, `hendrikmuhs/ccache-action` and `seanmiddleditch/gha-setup-ninja` are
  setup. CircleCI orbs are read from `policy/circleci_orbs.toml` or inline: an orb executor gives the job's OS and
  image. An unread action's hint now says to run its tool in a plain `run:` step or to pass `--fetch-remote`.
- **More settings that switch a gate off** are named as such
  ([#477](https://github.com/found-empty/emptyproof/issues/477),
  [#481](https://github.com/found-empty/emptyproof/issues/481)): .NET analyzer settings beside
  `<RunAnalyzers>false</RunAnalyzers>` or `<NoWarn>nullable</NoWarn>` are in place but not enforced; `pylint
  --disable=all` checks nothing; Checkstyle's, PHPMD's, eslint's and jscpd's limits past any real value fail nothing;
  and an eslint whose ignores cover every file meets no practice.
