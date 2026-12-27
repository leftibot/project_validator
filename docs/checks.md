# Checks

When each check passes. The [site](https://found-empty.github.io/emptyproof/docs/checks.html) adds why
each matters, how it is scored and each ecosystem's tools, with the anchor (`#check-coverage`) reports link to. To act
on findings: [Fixing findings](fixing.md). Where this page and [the rules](rules.md) differ, the rules decide.

## How code is judged

Each language is judged in each unit (build root or workspace member) holding code in it, wherever that code is: a C++
project's `scripts/release.py` makes Python one of its languages. A *format* (JSON, images, ...:
[Data](ecosystems/data.md), [File formats](ecosystems/file_formats.md)) is judged for hygiene only and makes no language
the project's. Vendored code is not judged; `--auxiliary` code is, at half weight. [The ecosystem
pages](ecosystems/) say what each check accepts per language, and a per-language check with no section on
a page is not asked of that ecosystem; `--support-matrix` prints the grid. A check's status is the worst of its languages'
and units'.

## Every check

| Check | Passes when |
| --- | --- |
| `ci-present` | at least one live CI configuration is found. A defunct one (see `ci-current`) is no CI, and no check counts what it runs. Without CI, the project's local checks are read as the pipeline (`--local-checks`), but they run only by hand: this check fails, naming them. Fails on placeholder CI, whose steps only `echo`, check out, set a toolchain up or ask a version (`policy/placeholders.toml`). When the only CI is an outside service nothing shows running (no README badge or history, `policy/ci_setup.toml`), UNKNOWN, naming it and the proof it needs (#887). CI whose every step runs only after merge (a schedule, a push to named branches) warns; only by hand (`workflow_dispatch`), fails (#917) |
| `tests-run` | each language's tests exist in each unit (a separate test project's count for all of them) and CI runs them. Fails when CI never runs them, or a run naming paths (`pytest tests/a`) leaves a test file out, naming it; a test filter not read (`-k 'not slow'`), or a path or unittest pattern not read (`pytest "$SUITE"`, `unittest discover -p "x*.py"`) beside a file left out, is UNKNOWN (#889). unittest selects below its start folder by its pattern (default `test*.py`), or by dotted names (`tests.a.test_a.Shop`: a package runs its `__init__.py` alone); with `--allow-unknown` that file fails as left out. A test that cannot fail (a CTest command `true` or `echo`) or whose body is empty is no test (`policy/tests.toml`). `ctest-runs` is its old name |
| `fuzz-testing` | each language with a fuzzer has fuzz targets in each unit and CI runs them (ClusterFuzzLite and CIFuzz count, for the `language` they fuzz and where they can fail CI, a schedule included: #890), from a kept corpus: committed seeds the run is given, a corpus restored between runs (`actions/cache`, a downloaded artifact), or continuous fuzzing (ClusterFuzzLite batch mode or corpus storage, OSS-Fuzz shown by its README badge; CIFuzz without that badge is unknown). Warns when the corpus starts empty on each run; fails when CI never runs the targets, or only property-based tests or a fuzzer without targets are found. Details show each run's fuzzing time (`-max_total_time`, `-runs`, `-fuzztime`, `fuzz-seconds`). Markers: `policy/fuzzing.toml` |
| `coverage` | A coverage tool CI runs measures branch coverage, or the finest coverage any known tool measures for the language. The result says how far CI takes it and the next rung: measured, reported (a report, or an upload to Codecov or Coveralls) or gated (a threshold, or a Codecov status target); path or MC/DC coverage is a bonus |
| `platform-matrix` | CI covers at least 2 operating systems, 2 toolchains (compilers or language versions) and 3 OS/toolchain combinations, counting only jobs that may build or test the project. SQL needs 2 database engine versions; browser JavaScript 2 browser engines its tests run in. A vmactions virtual machine counts as the system it boots |
| `ci-build-types` | every OS/toolchain combination in CI builds Debug and Release; each sanitizer CI runs, runs in a Debug and in a Release build. Fails otherwise; warns when a sanitizer runs in one of them only |
| `sanitizers` | sanitizers run in some configuration; code the build adds only on some platforms needs one run on them, asked only what its toolchains support |
| `compiler-warnings` | a strict warning set is enabled. Fails with none; warns listing what is missing. Fails for a product source file no CI build compiles, naming it; unknown where a target's sources are not all read (CMake; `reading.md`, "What a build compiles") |
| `warnings-as-errors` | warnings fail the build, the lint or the tests. Fails for a product source file no CI build compiles, as `compiler-warnings` does |
| `compiler-extensions` | compiler extensions are off (`-std=c++NN`, not `-std=gnu++NN`). `cxx-extensions` is its old name |
| `out-of-source-build` | the build prevents in-source builds. Fails otherwise |
| `compile-commands` | the build exports `compile_commands.json` for clang tooling. Fails otherwise |
| `top-level-guard` | tests and developer-only settings are built only when the project is the top level, so it works as a subproject. Fails otherwise |
| `hardening` | binary hardening (exploit mitigations the build inserts) is enabled. Fails with none; warns listing what is missing |
| `code-formatting` | CI enforces each language's formatting in each unit: a formatter that fails on unformatted code, or one whose rewrite fails the job (`git diff --exit-code`) or is committed and pushed to the change. A commit step whose push cannot work on a pull request counts by failing the job, and the result says the fixes do not land; a commit never pushed, or put in a separate pull request, counts for nothing (`policy/fix_commits.toml`). Fails when the formatting is defined but not enforced |
| `function-limits` | function length is limited: lizard with a length limit (`-L`, `--length`, `-T length=`, `-T nloc=`), or the ecosystem's own rule. A rule the settings turn off (RuboCop's `Metrics/MethodLength: Enabled: false`) fails |
| `static-analysis` | CI runs a static analyzer on each language in each unit (every one a language requires), with its checks defined where it has no useful defaults (in its settings file, or named by the run: `clang-tidy -checks=…`). Fails when one is configured but not run; warns when it runs short |
| `type-checking` | CI runs a static type checker on each dynamically typed language in each unit; strict mode is a bonus. Fails when one is configured but not run. tsc's strictness, as its reach, is the project file it reads: the one `-p` names, else the nearest `tsconfig.json` (#903) |
| `mutation-testing` | CI runs a mutation testing tool on each language in each unit, and something fails CI on surviving mutants (a break threshold, a non-zero exit, a check of the results); running it on a pull request's changes only is a bonus. A run that only reports survivors is report-only: FAIL. A skip marker (`# pragma: no mutate`, `// Stryker disable`, `#[mutants::skip]`) without a reason: FAIL |
| `action-pinning` | every action, reusable workflow and `docker://` image CI uses from elsewhere is pinned to a full commit SHA or digest, and every Dockerfile base image to a digest. Fails on a branch, a made-up SHA or no pin (an image, `docker://` too, without a tag or with `latest`); warns on a tag or an abbreviated SHA (`--allow-official-tags` accepts tags for `actions/` and `github/`). Skipped without reusable steps or base images |
| `ci-current` | every CI configuration is in use. Fails when one is certainly defunct (Travis CI with travis-ci.org badges only, or a retired build environment), and on a file or README badge of a service that shut down (`policy/retired_ci.toml`: LGTM.com, travis-ci.org); a `.travis.yml` nothing settles is unknown; warns when one last changed more than two years before another provider's. Skipped without CI and such a file or badge |
| `ci-lint` | CI (or a pre-commit hook) lints each CI provider's configuration: actionlint or zizmor for GitHub Actions, `glab ci lint`, `gitlab-ci-local --preview` or the CI lint API for GitLab, `circleci config validate`. Fails otherwise; unknown when an unread command may run one |
| `copy-paste-detection` | CI runs a duplicate code detector on each language in each unit: PMD CPD, jscpd, Duplo, Simian or CCFinderX where it reads the language. Fails otherwise; jscpd with no `threshold` exits 0 whatever it finds, so it does not count |
| `security-scanning` | CI scans each language's code in each unit for security problems: a multi-language scanner where it reads the language (CodeQL: the `languages` it is given), or its own security lints. A SARIF upload checked on pull requests warns |
| `secret-scanning` | CI or a pre-commit hook runs a secret scanner (gitleaks, TruffleHog, detect-secrets, ggshield, Nosey Parker). Fails otherwise; unknown when an unread command may run one. GitHub's own secret scanning is a setting a checkout cannot show |
| `dependency-management` | dependencies come from a package manager and are locked where the ecosystem expects it, in each unit. Warns when they are not locked or third-party code is committed (`third_party/`, `vendor/`, submodules) |
| `dependency-audit` | CI checks each language's dependencies in each unit against known vulnerabilities: the language's auditor, or osv-scanner, `trivy fs`, `snyk test`, GitLab Dependency Scanning or dependency-review where they read its lock file. Fails otherwise; skips where nothing is declared, or only what no known auditor reads (FetchContent) |
| `schema-validation` | CI validates each format's documents in each unit against their schemas. Fails otherwise |
| `schema-declared` | every schema declares its dialect and identifier. Fails listing what each leaves out |
| `schema-examples` | CI checks each format's schema examples in each unit: valid ones pass and invalid ones fail, or contract tests run. Fails otherwise |
| `schema-compatibility` | CI checks each format's schemas in each unit for breaking changes. Fails otherwise |
| `link-check` | CI checks the links of each documentation site, and of plain Markdown docs, and fails on a broken one; a scheduled run counts. Fails otherwise |
| `migration-safety` | CI checks database migrations in each unit for changes unsafe on a live database. Fails otherwise; skipped without migrations |
| `data-wellformed` | every data file of a format with a parser (JSON, TOML, YAML, XML, or a plugin's) parses, configuration directories included; files over 5 MiB are not parsed. Fails listing each file with line and column; test data is only reported |
| `large-files` | no committed file is larger than 5 MiB (`--max-file-size`) unless Git LFS or DVC stores it. Warns listing the largest |
| `file-soundness` | where the project holds images, PDFs, fonts, media, archives or glTF models, CI (or a pre-commit hook) runs a tool that checks them (ClamAV or YARA for every kind, or one that decodes the kind: `identify -regard-warnings`, pngcheck, jpeginfo, `qpdf --check`, veraPDF, fontbakery, ffprobe, gltf_validator; none decodes archives). Fails naming the kinds no tool checks; unknown when an unread command may check them |
| `repository-hygiene` | no Trojan Source characters or merge-conflict markers in code, paths differing only by case, names Windows can't check out, broken symlinks, or stray Git LFS pointers. Fails naming each; warns when only test code holds one |
| `security-policy` | a `SECURITY.md` (root, `.github/` or `docs/`) says how to report a vulnerability: an email, a link, or private vulnerability reporting. Fails without one or on GitHub's unedited template; warns when it does not say how to report |
| `license` | a license file holds a recognised license (an SPDX line, or a standard text). Warns when it is not recognised, adds a further condition to a standard text (a BSD text's fourth that is not the advertising clause, nor an alternative license), only names its license, disagrees with a manifest, or only a manifest or the README names it. Fails with no license file and none named |
| `dependency-updates` | an updater (Dependabot, Renovate, ...) updates everything the project depends on that one can: each unit's dependencies, and the versioned actions, orbs, includes, hooks and container images CI and pre-commit reuse (`policy/dependency_updates.toml`). Fails naming what is not updated; warns when releases are adopted without a cooldown, as by pre-commit.ci and Scala Steward, which cannot wait (#888) |
| `committed-artifacts` | no build output is committed (in a git checkout, only tracked files). Fails listing them |
| `vcs-ignore` | an ignore file (`.gitignore`, `.hgignore`, ...) ignores each ecosystem's build outputs. Warns when it misses them; one with no patterns is none. Fails a Dockerfile whose build context has no `.dockerignore` |

## Causes

A result short of the bar names its causes, the rows of `policy/causes.toml`; the ledger ("Where points are lost")
books its lines by them. A run lands on the causes that describe it.

- Every check of what CI runs: `absent`, `unknown`, `after-merge`, `labelled-pr`, `by-hand`, `cant-fail`,
  `turned-down` (its strongest tool below half strength), and a weaker way to run where its tools have one:
  `alert-threshold`, `new-findings-only`, `fix-mode`, `weaker-tool`.
- `no-core`: the rest without the core (`compiler-warnings`, `policy/warning_cores.toml`).
- `core-only`: core but not the rest, in every check with a rest (missing flags, a tag instead of a digest, no
  cooldown, an image built but not run, ...).
- `coverage`: `line-coverage`, `report-only`, `cant-fail` (a threshold of 0).
- `sanitizers`: `fuzz-only-sanitizer`.
- `ci-current`: `unproven`, `found`; `large-files`, `repository-hygiene`: `found`.
- `off-repo-rules`: a tool whose rules are set outside the repository (Sonar's quality profile). No recognised run
  lands on it yet: Sonar is read only as a CI setup.
- The ledger adds `reach` (code no run reaches beside code one does) and `turned-off` (what a tool's strength
  leaves).

## How CI is read

CI configuration is parsed: GitHub Actions (with matrices), GitLab CI (local includes, `extends:`, `!reference`), Travis
CI, CircleCI (with the orbs in `policy/circleci_orbs.toml`), Azure Pipelines, AppVeyor, Google Cloud Build, sourcehut
builds, Read the Docs and decent_ci (each `compilers` entry a job running what decent_ci runs for it). Jenkins,
Buildkite, Drone, Cirrus CI, Bitbucket Pipelines and Woodpecker are scanned heuristically.

A job is judged by what it runs: its commands, the commands those run in turn (scripts, make targets, package scripts,
tox environments, launchers such as `npx` and `uv run`), its image, environment and actions. A step whose `if:` is false
for a matrix combination does not run in it. A pre-commit hook counts only where CI runs it (pre-commit.ci, `pre-commit
run`, `pre-commit/action`). super-linter, MegaLinter and reviewdog count as the linters they run, on the files those
read; they only report where errors are off: `DISABLE_ERRORS`, MegaLinter's formatters unless
`FORMATTERS_DISABLE_ERRORS: false`, a reviewdog action without `fail_level` or `fail_on_error`. A job that names no
compiler counts as a C or C++ build with its runner's default (gcc on Linux, AppleClang on macOS, MSVC on Windows),
unless it runs only another ecosystem's tools (pytest, but no CMake, Meson or compiler); `--map` lists each job's
ecosystems.

## What counts, for every ecosystem

The ecosystem pages name tools and settings; these rules apply to all of them and are not repeated there.

- **CI must run it.** A tool counts where a CI job runs it, and a setting only where CI runs the tool that reads it.
- **It must be able to fail.** A run whose failure cannot fail CI (`|| true`, `continue-on-error`, `--exit-zero`) counts
  for half at most.
- **It must check something.** A run that checks nothing does not count, and the result names why: `--version`; a test
  filter matching no test (`pytest -k no_such_test`) or skipped tests (`-DskipTests`); every rule turned off; an
  exclusion matching every file (`policy/inert_commands.toml`).
- **It must reach the code.** A formatter, analyser or type checker given paths or exclusions counts for the share of
  the unit's product lines it reaches. Leaving out auxiliary code, or what an outside generator wrote (protoc, SWIG,
  bison, Cython, ...), costs nothing; leaving out the project's own generator's output does.
- **A setting counts where the build applies it.** A compiler or lint setting in a build file (warnings, warnings as
  errors, hardening, sanitizers) counts in a unit when every target compiling the unit's code gets it through the
  build's own scoping: a CMake target's flags reach the targets linking it, a Cargo package's `[lints]` that package,
  `Directory.Build.props` the projects below it. So do analyzer settings in build files (`CMAKE_CXX_CLANG_TIDY`, an
  analyzer package reference, `[lints.clippy]`); tool configuration files (`.clang-tidy`, clippy's own) count by
  their path. The ecosystem pages say how each build scopes.
- **A threshold must be able to fail.** A coverage floor of 0 gates nothing, and a function length limit of 1000 or
  more is no limit (`policy/thresholds.toml`). A threshold or limit that is not a number (`--fail-under=$MIN`, a bare
  `--cov-fail-under`, `-L $LIMIT`) is UNKNOWN, as a mutation break threshold is.
- **A formatter must check, not rewrite** (`black --check`, not `black .`), unless the job then fails on the change or
  commits it. A formatter with built-in defaults needs no settings file.
- **Multi-language scanners** count for the languages they read:

| Scanner | Reads |
| --- | --- |
| CodeQL | C, C++, C#, Go, Java, Kotlin, JavaScript, TypeScript, Python, Ruby, Rust, Swift |
| GitLab SAST | CodeQL's, and PHP, Scala, Elixir |
| semgrep | GitLab SAST's, and Lua, Julia, OCaml, Clojure, Dart |

- **A scanner must fail the job on findings** (`semgrep ci`, `semgrep scan --error`, `trivy config --exit-code 1`).
  One that exits 0 and uploads SARIF to GitHub code scanning (CodeQL, DevSkim, semgrep or trivy through
  `upload-sarif`) warns when a `pull_request` run uploads it: GitHub's code-scanning check fails only on new alerts
  above the repository's threshold. Uploaded only on push or schedule, or not at all, it is report-only (FAIL), as is
  GitLab SAST: blocking on it needs GitLab's approval policies.

## Known limitations

- A GitLab `include:` from another project, a URL or a template is not read.
- A GitHub matrix computed by an expression (`fromJSON(...)`) cannot be expanded; its values are unknown.
- Test fixtures and vendored code may be read as the project's: leave them out with `--exclude`.
