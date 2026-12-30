# Ground-truth rules

These rules override `docs/checks.md` and the ecosystem pages where they differ. Where they say nothing, the docs
apply. Dates and history are in the decision log at the end.

They judge facts. How the repository is read into facts (what a command runs, which files a build compiles, where a
setting applies) is in [reading.md](reading.md); how results become a score, in [score.md](score.md).

## Principles

1. **Judge the process, not the snapshot.** What is judged is the process that keeps code conforming. The status
   says whether that process has a hole; the score says how big the hole is.
2. **One ladder** for every check, language and unit. Importance changes a check's weight, never its status.
3. **All code is product** unless it is tests, the documentation site's, test data, vendored, or named by the project
   in the repository.
4. **Worst of.** Every unit and language is judged on its own code; the project's status is the worst cell.
5. **Only the repository counts.** Exceptions must be written in it, named and reasoned, and are listed in the
   report. Anything that depends on what is outside it is UNKNOWN, named, and hides only what it could change.
6. **A tool counts by what it really does,** not by its name or its owner.

## 1. The ladder

- **FAIL:** some product code has nothing in effect, or lacks the check's core (section 2). Nothing in effect means:
  - absent, or switched off;
  - configured but never run by CI, or run only by hand (section 5);
  - run so it can't fail: `|| true`, `continue-on-error`, a pipe without `pipefail`, a report-only mode. A step
    that continues on error can still fail the job: a later step that only fails (`exit 1`, after what it prints)
    runs `if:` that step alone failed (`steps.a.outcome == 'failure' || steps.b.outcome == 'failure'`, #783);
  - not reaching the code: a missed unit, folder or file (section 4), or a setting the build does not apply to it
    (a setting counts where the build applies it).
- **WARN:** in effect on all of it, but weaker than the bar:
  - the core is there but the rest is missing ("misses flags", section 2);
  - it measures lines where branches are required;
  - it runs only after merge (section 5);
  - it runs only on pull requests someone labels (the message says so; a label a workflow adds to every pull
    request is automatic: PASS);
  - its strength can't be confirmed: rules that live off the repository (SonarCloud, SonarQube quality profiles)
    are at most WARN. For Sonar that holds only when it can fail the change: a CI scanner waiting for the quality
    gate (`sonar.qualitygate.wait=true`). A scanner that only uploads is report-only (FAIL); automatic analysis
    with no CI step is an outside service (section 6).
  - it fails only GitHub's code-scanning check: a scanner exiting 0 whose SARIF a `pull_request` run uploads to code
    scanning (CodeQL, DevSkim, semgrep, Trivy), as that check fails only on new alerts above a threshold set in
    the repository's settings. Uploaded only on push or schedule it is report-only (FAIL), as are GitLab's SAST
    template (blocking needs the host's approval policies), `semgrep scan` without `--error` and `codeql database
    analyze` without an upload. `semgrep ci` is a gate.
- **PASS:** in effect on all of it and the bar met.
- **SKIP:** not asked: no section on the language's ecosystem page, no named tool supports the dialect, or nothing
  to judge (`dependency-updates` with nothing to update, `dependency-audit` with no dependency declared). A SKIP
  names what it saw when there is something worth a look (docs-site code no test reaches: its files and lines).
- **UNKNOWN:** whether it is in effect depends on something not read (an outside workflow may run nothing). Say
  what. An error unless `--allow-unknown`, which judges by what was read. In each cell:
  1. A defect the repository shows (a breaching suppression, a known gate that misses a file, a file that does not
     parse) is FAIL, whatever is unknown.
  2. An unknown that could add a gate, or its rest, lifts an absence FAIL or a rest WARN to UNKNOWN; never a PASS.
  3. An unknown that could weaken what was found (its reach, its selection, a setting not read) lowers a PASS or WARN
     to UNKNOWN.
  4. It hides only what it could change (section 6).

  Rule 1 comes before rule 2: code a known gate misses stays FAIL beside a job not read that might reach it.

  Across cells and parts the worst wins: SKIP < PASS < WARN < UNKNOWN < FAIL.

FAIL for nothing in effect holds for every check, `mutation-testing` included; it replaces "warns otherwise" in the
docs. A clean tree with no gate is still FAIL: a snapshot is not a gate. Each rung and each reason a result falls
short is a row of one table, `policy/causes.toml`, with its status and value. A run lands on the causes that describe
it, a line's status is the worst of them, and the ledger books each line under its first (after merge, labelled pull
request, core only, ...). The checks page lists the causes each check can land on.

**"In effect"** depends on the kind of check:

- **Gate** (tests, lint, formatting, warnings as errors, type checking, sanitizers): runs before merge and its
  failure fails the job.
- **Measurement** (`coverage`): measured in CI and enforced by a threshold that fails CI; measured only is
  report-only.
- **Setting or service** (`dependency-updates`, shell strict mode): present and not switched off.
- **Property** of the repository or build (`security-policy`, `license`, `compile-commands`,
  `out-of-source-build`, `top-level-guard`): present.

**Status and score.** Each result splits its lines by cause (a histogram): passing, warning (and why), absent or
not known. A line is worth the product of its causes' values (`policy/causes.toml`: warn rows 0.5, absent and unknown
0); a slot fills the mean over its lines, times its strongest tool's strength, with no cliff. A passing place whose
strongest tool is below half strength warns, turned down; at no strength it is absent. A FAIL keeps the share of code
its gates reach; a WARN for code gated only after merge keeps its pre-merge lines whole. So a pre-merge gate missing
5% (FAIL, 0.95) can outscore an after-merge gate on everything (WARN, 0.5). The share is not capped: a cap would make
the score depend on layout. Folding the languages of one place keeps each language's lines. The tool-reach checks
(formatting, analysis, type checking, warnings, coverage) give each file's lines the causes of the strongest tool
reaching it: code gated before merge keeps its own, code only runs after merge reach adds after-merge to them, code no
run reaches is absent. A breach, code no build compiles, or a file a target compiles without a setting makes its files'
lines absent; the rest keep their causes.

**Evidence beats configuration.** A file in the repository that breaks a check a CI gate seems to run shows the gate
is not in effect for it (an ignore, a path filter, a mode that can't fail): FAIL, naming the file and the gate.
Applied where a breach is seen without running tools: a data file that doesn't parse though CI runs a parse check,
a schema file that fails its schema though CI validates it. (Strict mode has no gate to catch: it is judged directly
by the core rule, section 2.) Test data, vendored and outside-generated code, and allowed suppressions
(section 7) are not breaches.

## 2. Core and rest

Each check names its core in a policy table. Without the core: FAIL. Core but not the rest: WARN. Both: PASS.

**The strongest tool wins,** for every check several tools can do. Each file takes the strongest tool reaching it; the
check is the worst across files. Stronger means a better rung (before merge, after merge, UNKNOWN or unproven, by hand
or absent), then core and rest over core alone. A weaker tool never lowers a file's verdict; an unknown one follows the
unknown rule (section 1). A suppression counts only when it
silences a file's strongest tool (`# noqa` silences ruff too; any case, and `# flake8: noqa` the whole file).

The core is the setting that makes the gate act on the language's standard set (its recommended warnings fail the
build; one sanitizer runs). The rest goes beyond it (extra warning groups, a second sanitizer). A setting covering
only named warnings is never the core. The per-language table lives in the policy files
(`compiler-warnings`: `policy/warning_cores.toml`), drafted by this principle and reviewed by the maintainer. Cores
agreed so far:

- **Shell strict mode:** `-e` (PowerShell: `$ErrorActionPreference = 'Stop'`). Rest: `-u` and, for bash and zsh,
  `pipefail`.
- **`compiler-warnings`:** `-Wall` or its equivalent. Rest: `-Wextra` and the rest.
- **`warnings-as-errors`:** a flag making a category or all warnings errors (`-Werror`, `-D warnings`,
  `-D clippy::all`, `-bb`). One named warning (`-Werror=x`) is not. Rest: all warnings. Python (`-W error`,
  `PYTHONWARNINGS=error`, pytest `filterwarnings = error`) is asked, reaching the code that runs with it, as for
  `compiler-warnings`.
- **`compiler-warnings` by language:** where warnings are on by default (C#, F#, Kotlin, Rust, Python's test run), the
  core is the defaults not lowered. Java: `-Xlint`; Scala: `-deprecation -feature -unchecked`. Rest: C# `Nullable` plus
  `AnalysisMode` Recommended or All; F# `<WarnOn>`; Java `-Xlint:all`; Scala `-Xlint`; Rust an allow-by-default group;
  Python `-X dev`; Kotlin none. Python code is reached by a CI run of it (a test runner or the script itself), as
  compiling reaches compiled code; code nothing runs is missed. Each tool counts under its own check: clippy is
  `static-analysis`, `EnforceCodeStyleInBuild` is `code-formatting`, warnings made errors are `warnings-as-errors`.
  .NET analyzer packages and `EnforceCodeStyleInBuild` report at the severity `.editorconfig` gives their rules: a
  build fails on them only with warnings as errors (or their own rules as errors, `-warnaserror:RCS1001`,
  `<WarningsAsErrors>`) for every project they reach, or with their rules (IDE0055, the Style category), or every
  diagnostic, at `error` in an `.editorconfig` above every such project; otherwise their run cannot fail (#964).
  A known limit: a severity an `.editorconfig` sets in a section (`[tests/**.cs]`) counts for its whole folder, as
  what is read keeps no section.
- **`sanitizers`:** any one run before merge (ASan, Valgrind, UBSan, TSan, MSan, Go `-race`, Miri). Rest: the rest of
  the language's standard set. C and C++: a memory checker (ASan or Valgrind) plus UBSan; any one alone, TSan or MSan
  included, is WARN. C, C++ and Objective-C units whose build files show threads (`Threads::Threads`, `-pthread`,
  Meson's `dependency('threads')`) where a toolchain that can run TSan builds them also need TSan in the rest (#660,
  #709). Go: `-race` (plus ASan where there is cgo code). Rust: Miri; `-Zsanitizer=address` alone is WARN; TSan, nightly
  only, is a "You could also use" note where the crate depends on a threading or async runtime or has `unsafe` code.
  Other languages: in the core table.
- **`fuzz-testing`:** CI runs the fuzz targets. Rest: a kept corpus, either committed seeds the run is given (or reads
  itself: `fuzz/corpus/<target>`, Go's `testdata/fuzz/` and `f.Add`) or a corpus restored between runs, or continuous
  fuzzing (ClusterFuzzLite batch mode or corpus storage; OSS-Fuzz, an outside service shown by its badge). Without the
  rest, WARN: the corpus starts empty on each run. Each run's fuzzing time is shown, not judged (#557).
- **Properties:** core present, the rest missing: WARN. Present and complete: PASS. Absent: FAIL.
  - `license`: core, a license declared somewhere (license file, manifest or README); rest, a license file at the
    root with the recognised full text, matching the manifest.
  - `security-policy`: core, a SECURITY.md of the project's own (not GitHub's unedited template); rest, it says how
    to report privately (an email, a link, or private vulnerability reporting).
  - `out-of-source-build`, `compile-commands`, `top-level-guard`: one setting each (any one guard form for
    `top-level-guard`), no rest: present PASS, absent FAIL.

Bars that are not flags:

- **`coverage`:** branch coverage measured in CI and enforced by a threshold that fails CI: PASS. Measured but not
  enforced, so it can decay unnoticed: report-only, FAIL, like any gate that cannot fail CI. A zero threshold
  enforces nothing; a blended line-and-branch threshold (coverage.py) and a Codecov status target count. Enforced
  line or statement coverage where the language has a branch tool: WARN. Statement coverage where it is the finest
  (Go) counts as branch. None: FAIL. MC/DC or path coverage enforced by its own threshold (gcovr
  `--fail-under-condition` with `-fcondition-coverage`, dotnet-tarp `--tarp-fail-under-mcdc`) earns extra credit
  (`finer_coverage` in `policy/score.toml`); measured only, a note (#511).
  A report's threshold (`coverage report --fail-under`) gates what the runs before it in its job measured: a
  run's `--source` replaces the settings' `source`, and the report's own `--include` keeps to its paths (#763).
- **`dependency-updates`:** FAIL: no updater, switched off (`open-pull-requests-limit: 0`, `"enabled": false`, an
  ignore matching all), or something that can be updated isn't (name it). WARN: no cooldown (Dependabot `cooldown`,
  Renovate `minimumReleaseAge`; any length). PASS: everything covered, with a cooldown.
- **`data-wellformed`:** a file that doesn't parse, or that nothing in CI parses: FAIL. CI parsing all: PASS. A
  formatter's run (`prettier --check`, `biome check`) parses the files it reaches, by its settings and arguments,
  as for code; where what it reaches is not known, the files nothing else parses are UNKNOWN (#749). A parser's
  run (`yamllint`, `jq`, `check-jsonschema`, the `check-json` hook) parses the files it names or its hook selects;
  one naming only files outside the checkout (`$RUNNER_TEMP`) parses none, as does `jq`, `jsonlint` or `yq` given no
  file: it reads its standard input. A filter, an option's values (`jq --arg n v`) and a filter file (`jq -f`) are no
  files (`policy/command_lines.toml`). Validators of data (`ajv`, `frictionless`,
  `ansible-lint`, Redocly) parse what they are given, prettier parses XML with its XML plugin, and build tools read
  their build files (`pubspec.yaml`, `buf.yaml`, `Chart.yaml`, `packages.lock.json`) (#759): the one where they run
  or above it, or in a folder they are given; a workspace's members' too (Cargo, Maven); an image build its `-f`
  Dockerfile, else its context's (#866).
- **`schema-validation`:** any file with a published schema not validated in CI: FAIL. A program refusing an invalid
  manifest or lock file (`cargo`, `npm`) validates the one it reads, as above (#866).

## 3. Product, auxiliary, test data

- **Product:** all code but the roles below (tests, the documentation site's, named auxiliary, test data, vendored),
  wherever it is and whatever its size: `scripts/`, `tools/`, `ci/`, `docs/`, `examples/`, `benchmarks/`, a root
  `release.sh`, one C file in a C++ project, a generator in `src/`, a testing library, code in hidden service folders
  (`.github/`, `.ci/`, `.devcontainer/`, ...). Build files (CMake, Bazel, Meson) are product at full strength.
- **Every language in every unit is asked every check;** the score weighs each by its share of the lines. There is
  no automatic "main language".
- **Reduced tier:** its FAIL is a FAIL, scored at half weight (`policy/score.toml` `[tiers]`: each tier's weight and
  the checks it is asked); `--require-tier core` leaves it out of the exit (#934). Three ways in:
  - **Tests,** automatically: identified by test directories, test file names, test frameworks; a unit of tests is
    auxiliary as a whole (a unit of templates is product, below). Fuzz harnesses
    (by their entry point or framework) are tests; whether they run is `fuzz-testing`'s question, not `tests-run`'s.
  - **The documentation site,** automatically: identified by its configuration (Sphinx, MkDocs, Jekyll, VitePress, ...;
    plain Markdown by a root `docs/` folder) and judged by its own page, which lists each generator met. Code the site's
    configuration is or names (its config file, `.vitepress/`, Sphinx extensions on its path, `html_js_files`,
    `html_static_path`, the sidebars and local plugins a Docusaurus configuration names, MkDocs `extra_javascript`,
    the folders a build copies or loads (`policy/site_folders.toml`: Hugo's `static/`, `assets/` and `themes/`, ...),
    and what those load at build time: theme imports, data loaders) is the site's: auxiliary, asked by its language
    what the table below gives it. Code its pages only display (`<<<` snippets) is product, like `examples/`. A Sphinx
    conf.py or mkdocs.yml that does not parse names none: the code it would load stays product, and "About the
    project" says why. Other code inside `docs/` is product; an app that serves the documentation (Next.js) is product.
  - **Named auxiliary code:** anything else, only when the project names it in the repository file.

  Both automatic roles are identified by their tools, never guessed from folder names.
- **Auxiliary code (tests, the site's and named) is asked only** `code-formatting`, `static-analysis`,
  `type-checking`, `compiler-warnings`, `warnings-as-errors`, `security-scanning` and `data-wellformed`
  (`policy/score.toml` `[tiers.auxiliary]`). Not asked: tests, coverage, sanitizers, fuzzing, mutation, hardening,
  platform matrix, dependency checks. Each role, by check:

  | Checks | Product, examples included | Tests | The site's code | Named auxiliary | Test data, vendored |
  | --- | --- | --- | --- | --- | --- |
  | The seven above | full weight | half weight | half weight | half weight | not judged |
  | `tests-run`, `coverage` | full weight | not asked | not asked, shown as SKIP | not asked | not judged |
  | Every other check of a unit's code (sanitizers, dependency checks, ...) | full weight | not asked | not asked | not asked | not judged |
  | Checks of the whole repository (`license`, `ci-present`, ...) | one answer for the repository | | | | |

  The site's code shows these two as SKIP, so its page says what it saw there (2026-12-08); test code has no such
  page. Examples are product unless named auxiliary, so they are asked tests. A unit of tests alone is not asked the
  dependency checks.
- **Failsafe:** auxiliary code (the site's, the repository file's, `--auxiliary`, outside `--primary`) together at
  33% or more of its unit's code lines is product; auxiliary data at 33% or more of its unit's data files likewise. A
  unit with no product code (data) is measured against the repository's. Code is every language, build files,
  Dockerfiles and notebooks (their code cells); data, the other files `data-wellformed` parses, each one file.
  Not counted: tests, vendored code, and what an outside generator or a package manager wrote (lock files). Build
  files are never auxiliary by `--primary`. The report says what the failsafe made product (`policy/score.toml`
  `[tiers.auxiliary]`).
- **Test data** (deliberately bad code: fixtures, test inputs, rule examples) is not judged. Known layouts are
  recognised: `fixtures/`, `testdata/`, `corpus/`, ..., and known spellings of an established convention (Jest's
  `__fixtures__`; `__mocks__` is test code, judged as tests). Anything else fails until the project names it in the
  repository file. No new name patterns: pylint's `doc/data/messages/*/bad.py` fails until named. A tool's own
  exclude settings declare nothing, with one exception: test files a test runner's configuration keeps out of
  collection (pytest `norecursedirs`, Jest `testPathIgnorePatterns`, Vitest `exclude`) on every platform CI runs
  are test data. The report
  lists each such path and the setting that excluded it.
- **The repository file,** `.emptyproof.toml` at the root, holds the auxiliary, test-data and vendored names,
  each with its reason (for vendored, the upstream). Vendored code is not judged and still counts as committed
  third-party code for `dependency-management`. Files or directories, exact paths, no wildcards (a wildcard silently
  exempts product code). The report and ledger list every entry.

  ```toml
  [auxiliary]
  "tools/gen" = "code generator run by hand"
  [test-data]
  "doc/data/messages" = "rule examples, deliberately bad"
  [vendored]
  "lib/models/dav.js" = "copy of tsdav 2.0.3"
  ```

- **On the command line,** `--auxiliary`, `--primary` and `--exclude` work only for trying things: the report says
  "given on the command line, not from the repository", the score records the lists used, and
  `--compare`/`--no-regression` refuse two runs whose lists differ.

## 4. Units, languages, reach

- One grid of units by languages ("unit" in code and UI). A language's verdict is the worst of its units'; a unit's
  the worst of its languages'; the project's the worst cell. This is also the CI gate: one failing unit fails the
  run.
- Every check is judged per unit, by the unit's own code: run checks (tests, analysis, coverage, sanitizers,
  compiler flags, ...) and content checks (strict mode, function limits, schemas) alike.
- **Reach:** a tool-based check (formatting, analysis, type checking, warnings, coverage) whose tools miss any
  product code is FAIL, whether a whole unit or one folder, with no size threshold. Name each missed folder with its
  lines and share: the highest folder no run reaches any of, and a missed file beside reached ones by itself
  (#750). Example: rich's `mypy -p rich` misses `examples/`, `benchmarks/`, `tools/`.
  Only runs that enforce the gate count: a formatter run that only rewrites, or a coverage run with no threshold,
  reaches no code (#740). A run that cannot fail CI is named with the code it does not reach, as a gating run is;
  one that reaches none of a language's code is said to run on none of it (#760).
  Code only an untargeted platform compiles (build tags, platform guards in build files) is missed unless a CI
  job builds or analyses it for that platform.
- **Compiled in CI:** a product source file no CI build compiles fails `compiler-warnings` and
  `warnings-as-errors`, named with why (#717). The slot keeps the share of the lines a build may compile. Which files a
  build compiles is read from its build files ([reading.md](reading.md#what-a-build-compiles)).
- **A setting counts where the build applies it:** a practice setting (warnings, pedantic, warnings as errors,
  hardening, sanitizers and like compiler or lint settings) counts for the code it reaches through the build's own
  scoping: the lines of a file a target compiles without it are absent, the rest keep its causes (#938), and the
  result names those targets (#727); a build-run analyzer set on some targets reaches only their files. Each build
  system's scoping is in [reading.md](reading.md#where-a-build-applies-a-setting).
- **Declarations** (`.d.ts`, `.pyi`) hold nothing that executes: `coverage` and `sanitizers` SKIP them, naming
  their files and lines. Type tests (tsd, `lab -Y`, Vitest typecheck, `*.test-d.ts`, mypy `stubtest`) count as
  their tests: `tests-run` asks a unit and language holding only declarations for them; beside tested code they
  need none of their own. Other checks ask them as usual.
- **Build-time code** (Rust `proc-macro = true` crates, `build.rs`, and crates only those depend on) runs in the
  compiler or the build, where no sanitizer reaches: `sanitizers` SKIPs it, saying so. What it generates is sanitized
  where its users run. Other checks ask it as usual.
- **Templates** (`dotnet new`, cookiecutter, copier, a `create-*` script's files) are product in their target
  language, whatever their markup: reached when CI instantiates them and runs the checks on the result
  (CleanArchitecture's `dotnet new ca-sln`, then build and test), else missed; one with several targets in each.
  An in-repo generator's templates (`.liquid`, `.j2`), whose output is committed and judged itself, are the
  generator's source in their template language.
- **Discovery:** every file kind with a known checker gets a verdict wherever it lives, CI and hidden folders
  included (data files in `.github`, `.devcontainer`). Nothing checking it is FAIL, naming the tool. Silence about a
  checkable file is the worst outcome.
- **No ecosystem page:** code in a language with no page is listed as "not judged: no ecosystem page" with its
  lines, unscored. Pages are added for the languages met that have checkers (Meson, Perl, Cython); Objective-C and
  Objective-C++ are judged by the C and C++ pages. Developer-environment files (`.nvim.lua`, `flake.nix`,
  `.devcontainer/`) are product unless named.
- **Units with no tests:** `tests-run`, `coverage`, `sanitizers` and `mutation-testing` are all judged, and FAIL.
- Tools for practices no check asks for (spelling, licence headers, `.editorconfig`, commit messages) are listed
  under "You could also use", unscored. A tool that checks files the project has belongs in a check.

## 5. When a job runs

- **Before merge counts:** `pull_request`; `merge_group`; a push to any branch (no branch filter, or only
  `branches-ignore`); GitLab with no `rules`/`only`, or merge-request pipelines. Any other provider runs at its own
  default trigger unless its configuration narrows it (`policy/ci_setup.toml`); a trigger set outside the repository
  (Jenkins, Buildkite, Cloud Build) is UNKNOWN for before merge.
- **`pull_request_target`** counts only when the job checks out the pull request's code: `actions/checkout` with
  `ref:` the head sha, head ref or merge ref, or the same `git fetch`. Otherwise it cannot fail the change: no gate
  credit, and its unknowns hide nothing.
- **After merge only is WARN:** a schedule; a push limited to named branches (the default or release branches, or
  any written without a pattern: `[master, develop, clang-format]`, #765); a tag-only run.
- **By hand only is FAIL:** `workflow_dispatch` only; pre-commit's `manual` stage; without CI, the local checks
  (`make check`, pre-commit's hooks, ...), which are read as the pipeline but run only by hand.
- A schedule counts fully for `fuzz-testing`, `mutation-testing`, `dependency-audit`, `link-check`.
- A trigger expression that can't be settled: only "before merge" is UNKNOWN.
- A job skipped when a change-detection job of the same workflow finds only files it never reads runs before merge
  for every change it could affect (#542).
- A background command can fail CI only when its `$!` is recorded and later named by a `wait` whose status is
  checked (`if ! wait "$pid"`, `wait "$pid" ||`, or under `set -e`; go-github's per-module loops).
- Without `set -e`, a command can fail CI only when nothing runs after it: the script's last command, or the last
  of an `if` or `case` branch whose compound commands end the script (#775).
- A job is a platform the project is built on (`platform-matrix`, `ci-build-types`) only when it builds, compiles or
  tests: a build or compiler (`builds` in `policy/inert_commands.toml`), a tool's test run, or an action that may
  build. One that runs what is not read (a project script no command is read from, such as a Python one) may build. Any
  other job builds nothing, whatever else it runs: formatting, analysis, linting, publishing (#773).
- A cmake configure naming a preset (`--preset debug`) and no `-DCMAKE_BUILD_TYPE` builds the type the preset sets,
  read from the project's CMakePresets.json; a preset it does not define (`conan-release`, which Conan writes) is
  UNKNOWN (#767).
- An Emscripten build (`emcc`, `em++`, `emcmake`, the emsdk action) is its own compiler and platform, `emscripten`,
  judged like any other combination; CMake's `Clang` and code under `if(EMSCRIPTEN)` apply to it (#725).
- A compiler a job names for Fortran alone (gfortran, ifx and ifort, flang) is its Fortran compiler only: C and
  C++ there are built with the compilers it names for them, else the runner's default (#777).

## 6. Outside the repository

The validator judges the project's own definition, including the CI code it names in other repositories; never host
or service state.

**Unknowns are contained.** An unknown hides a check only if what it might run could change that check's status:

- **By language:** an unknown inside a CI job hides only the languages that job is known to build (setup actions,
  toolchains, compilers, commands it reads). A job that shows none hides every language. An unknown outside jobs (an
  unreadable script) hides every language.
- **By timing:** by hand, `continue-on-error`, or `pull_request_target` without the pull request's code hides
  nothing (FAIL either way). A schedule or tag-only run hides nothing where a pre-merge gate already passes; where
  the check would otherwise FAIL it hides the after-merge WARN; it hides fully the checks a schedule counts for.
- **By what meets it:** an unread job or command hides a practice only where a command, a tool's run or a build
  option could meet one of its requirements. What only the build files meet (`out-of-source-build`,
  `top-level-guard`) it does not hide (#778).

**Outside workflows and actions** (a reusable workflow from another repository, a shared library, an action whose
behaviour can't be known, given commands as inputs):

- Fetched from any public host CI names (self-hosted GitLab such as `gitlab.gnome.org` included), whole: an action
  with the files it runs, a GitLab component or remote `include:`.
- Never trusted by name or owner; GitHub's own actions are listed by name, with what their documentation says they run,
  like any other (`policy/inert_actions.toml`). CodeQL's `autobuild` runs nothing for interpreted languages and, for
  the compiled ones its job analyses (#747), the build system its documented order picks (a build script, autotools,
  CMake, make; `dotnet build`; Gradle, Maven; `go build`): read as that command. None matching is unknown, in that
  language (#754). CodeQL analyses the languages its `init` step names (`languages`;
  `policy/codeql_languages.toml`), and those it detects when it names none; a name the files do not settle leaves
  its other languages unknown, and what `autobuild` builds. A `github-script`
  call starting a literal program with literal arguments is that command (gating only if the call throws on failure);
  a computed one is unknown. `--fetch` fetches what
  CI names into a cache (pinned refs once; tags and branches again each `--fetch`); judging reads only the cache.
- Without the cache: each check that part could decide is UNKNOWN, naming it and saying `--fetch` reads it. It can
  only add gates (rule 2 of UNKNOWN, section 1). It hides only in the
  languages its job is known to build (section 6), all of them if none is known; `with:` inputs naming a command, tool
  or path narrow that to the languages they show.
- The ground truth is labelled from the same cache.
- Private ones stay UNKNOWN, saying why: no override, no tokens, no project-written claims.
- `ci-present` passes if CI runs before merge (on push or pull request), as for gates: only after merge warns, only
  by hand fails (#917). `dependency-updates` is still judged.

**Outside configuration** (a parent POM, a Renovate preset from another repository, an ESLint shareable config,
`tsconfig` `extends` from a package, a Gradle convention plugin): treated as outside workflows, fetched by `--fetch`
from git hosts or package registries. A tool's built-in presets (`config:recommended`, `eslint:recommended`,
Checkstyle's `sun_checks.xml`) are part of the tool, known from its documentation.

**Container images that run checks** (an image run with its own entrypoint or scripts; not a job's `container:`, whose
steps are read) are outside code too: `--fetch` reads the image's config from the registry (no layers) and fetches the
repository and revision its OCI labels name. With no labels, UNKNOWN, saying so. A tool named in the command narrows
what it hides; a mounted checkout with none named hides every language. Network and mount options and variable names
narrow nothing.

**Which CI runs.** Nothing in a repository proves any CI runs.

- CI its host runs by default (GitHub Actions, GitLab CI, SourceHut) is assumed to, wherever the repository is
  mirrored. The git remote decides nothing.
- A provider that needs setup outside the repository (an app installed, a project imported, a pipeline or trigger
  created: every provider in `policy/ci_setup.toml` but the host's own) earns gate credit only with evidence in the
  repository that it runs: a live status badge in the README, history keeping it current beside other CI, or for Read
  the Docs a link to the site it builds. Its configuration (`.travis.yml`, `.readthedocs.yaml`, a `ci:` section for
  pre-commit.ci) is not evidence. Without it, the checks it would decide are UNKNOWN, limited to what it runs, saying
  why; `ci-current` is UNKNOWN on it (an error unless `--allow-unknown`), booked as "CI configurations with no proof
  they run". pre-commit.ci does not run the hooks its `ci: skip` names.
- When such an unproven service is the only CI, `ci-present` is UNKNOWN too, naming it and the proof it needs (a
  badge); with proof, PASS.
- No definition in the repository (a TeamCity server with no `.teamcity/`): absent, `ci-present` FAIL.
- Defunct CI (certain evidence, or left behind) is excluded and counted against in `ci-current`.

## 7. Suppressions

- Rules switched off inline, or for some paths in configuration: a suppression, judged below. A marker inside a
  string literal switches nothing off (#969).
- A path excluded from the tool entirely, or with every rule switched off for it in configuration (ruff `ALL`,
  `-*` in a subfolder's `.clang-tidy`): missed code, FAIL (reach, section 4), whatever the reason.
- A rule switched off everywhere: the project's own bar, priced in the tool's strength.
- Unsafe Rust (`unsafe` block, fn, impl, trait) switches off the compiler's safety checks: a suppression, so each
  use needs a reason, a `// SAFETY:` comment (or `clippy::undocumented_unsafe_blocks` denied before merge). An
  `unsafe fn` or `unsafe trait` may give it in a doc comment's `# Safety` section instead (the Rust norm,
  `clippy::missing_safety_doc`). One without breaches `compiler-warnings`, the silenced tool's check (#661).
- Mutation skip markers (mutmut `# pragma: no mutate`, Stryker `// Stryker disable`, cargo-mutants
  `#[mutants::skip]`; in configuration cargo-mutants `exclude_re` and `exclude_globs`, PIT `excludedMethods` and
  `excludedClasses`) switch off the mutation tool: suppressions. An equivalent mutant is the legitimate case, so each
  needs a reason; a marker without one breaches `mutation-testing`.

A suppression is an allowed exception only when it:

1. **says what it switches off.** A tool with rules names them (`E501`, `no-console`); naming none is a breach
   where the syntax can name one (`# type: ignore[code]`). Where it can't (`@ts-expect-error`, `@ts-ignore`), the
   reason alone allows it. A formatter covers a marked region (`off`...`on`) or one statement or item (`fmt: skip`,
   `prettier-ignore`, `#[rustfmt::skip]`) and needs no reason; an `off` never turned back on (`fmt: off`,
   `clang-format off`), or Rust's `#![rustfmt::skip]`, is file-wide, allowed only with a reason.
2. **gives a reason:** non-empty text beyond the markers, in the tool's own syntax (ESLint `-- reason`,
   Rust `reason = "..."`) or a comment on the same line or the line above (doc comments too), in every language. The
   line above counts only as a comment of the file's own language (`policy/comments.toml`): `#pragma GCC diagnostic
   push` in C++ and `#[inline]` in Rust are none (#711). A suppression that is a directive, attribute or annotation
   may stand in an unbroken run of such lines (C and C++: `#pragma` and the conditionals `#if` to `#else`; Rust
   attributes; Java annotations): the comment above the run gives the reason of each suppression in it. Any other
   line ends the run: a blank one, `#include`, `#define`, `#endif`, code. For configuration (ruff
   `per-file-ignores`, ESLint `overrides`, a `.clang-tidy` in a subfolder): a comment beside the entry. A file format
   with no comments (JSON) is judged on rule 1 alone. clang-tidy's `-checks=` and `--config=` on a CI command line
   count as a `.clang-tidy`'s settings, for the whole project as a compiler's `-Wno-…` does; `-checks=` is added to
   the checks of the settings that apply, and a `.clang-tidy` counts for function length only where some run takes
   its settings from it. `--config-file=` reads the file it names in place of a `.clang-tidy` (#792).

Anything else is a breach of the silenced tool's check (clippy, `noqa`, `NOLINT`, `eslint-disable`:
`static-analysis`; a rustc lint, `#pragma warning`: `compiler-warnings`; `@ts-ignore`, `type: ignore`:
`type-checking`; a formatter marker: `code-formatting`). The check FAILs for that unit, naming file and line (for
configuration: the entry, for the files it covers). Its file's lines fill nothing; the rest keep what they fill. A
FAIL keeps the share of lines where every requirement holds at once: reached, compiled, no breaching suppression in
the file. Allowed suppressions weaken the tool's strength; a breaching one does not, so each counts once. The report
lists every suppression with its reason and groups identical reasons, so filler is visible; it does not judge a
reason's quality.

A rule `policy/test_idioms.toml` lists as wrong for test code (`assert` in pytest, fixture passwords, chai's
expressions, `unwrap` in Rust tests) switched off only for test paths is no suppression: no reason needed, no strength
lost (#558). Switched off for product code, it is one like any other.

## 8. Per-check specifics

### Tests (`tests-run`)

- Every test file the unit owns, or that another unit's tests are known to lend it, is selected by a run before
  merge. One no run selects is FAIL, naming it. A unit with product code and no tests, own or lent, is FAIL, however
  small (a facade); its message points to `[auxiliary]` in the repository file for examples and demos.
- A test registered in a build file (`add_test`, Meson's `test()`) is a test wherever the file is, `examples/`
  included (#718).
- Selection is read literally: whole-suite commands (`pytest`, `go test ./...`, `cargo test`, `ctest`) select all;
  paths, packages and `-p` narrow it; selection not read (`-k` expressions, variables) is UNKNOWN for that unit.
- The `test` target of a build tree the job configures with CMake (`make test`, `ninja -C build test`,
  `cmake --build build --target test`) runs CTest, whichever generator builds it; `ninja test` elsewhere is Meson's
  (#798).
- Whether the code is exercised is `coverage`'s question, for tests and fuzzers alike.
- **Code the host's build compiles** (C or C++ in a Python extension, an R package's `src/`, cgo) passes
  `tests-run` when the host's tests run: they load and exercise it. The message says so. `coverage` and
  `sanitizers` are still asked of that code itself (gcov after pytest; an ASan build). Code the host doesn't build
  (a JavaScript package in a Python project) needs tests of its own.
- Vitest's typecheck (`--typecheck`, `typecheck.enabled`) is `type-checking` for the units holding the test files
  its `typecheck.include` selects; imports are not followed.

### Fix mode (`clang-format -i`, `prettier --write`, `ruff check --fix`, MegaLinter `APPLY_FIXES`)

- Counts as running the tool when the fix fails the job (`git diff --exit-code` after it, pre-commit) or lands in
  the change (autofix.ci, pre-commit.ci autofix, a step committing fixes to the pull request): the merged code meets
  the bar.
- Otherwise the fixes are thrown away: a formatter is report-only (FAIL); a linter is WARN, failing only on what it
  can't fix (core without the rest).
- A commit step lands a formatter's fixes on a pull request where it or the checkout's `ref:` names the branch, or the
  action pushes to the pull request's branch by itself (`policy/fix_commits.toml`); a push to any branch runs the job on
  the change's own branch. `autofix-ci/action` lands them through its app, whatever is checked out. Elsewhere the
  checkout is of no branch and the push fails: the fix counts by that failure, and the result says it does not land.
  Thrown away: a push that cannot work and cannot fail the job, a commit never pushed, a separate pull request. What the
  files do not show (token permissions, branch protection, a fork) is not judged.

### Shell

- `compiler-warnings` is strict mode in every script with a shebang, and in every `.ps1`, shebang or not. Complete
  forms: `set -euo pipefail` (bash, zsh), `set -eu` (sh), `Set-StrictMode -Version Latest` and
  `$ErrorActionPreference = 'Stop'` (PowerShell). Shebang flags count.
- Judged per script by the core rule (section 2): bash or zsh with only `set -eu` is WARN, as is PowerShell with
  `$ErrorActionPreference = 'Stop'` but no `Set-StrictMode`. A unit is the worst of its scripts; each script fills
  as one item of its own cause. A later `set +e` or `set +u` undoes it. `trap ... ERR` doesn't replace `set -e`.
- `static-analysis`: shellcheck runs. `warnings-as-errors`: shellcheck fails on any finding.
- zsh: not asked `static-analysis` or `warnings-as-errors` (shellcheck doesn't support it). zunit tests are asked;
  `code-formatting` is asked (shfmt supports zsh).

### Sanitizers

- Valgrind's memcheck before merge finds memory errors as ASan does. It is recognised as `valgrind`,
  `ctest -T memcheck` or a dashboard that runs that step (`ctest -D ExperimentalMemCheck`),
  `meson test --wrapper valgrind`, or CTest's `MEMORYCHECK_COMMAND` found as valgrind in the build, behind an option
  like a sanitizer flag.
- A memory checker alone (ASan, Valgrind) or UBSan alone: WARN, naming what is missing ("found valgrind memcheck",
  UBSan missing). Both: PASS.
- Fuzzers run under sanitizers before merge (CIFuzz, ClusterFuzzLite) are judged like any sanitizer run. Reach is
  what the fuzz build compiles and links: a unit it never builds FAILs. Units it builds are WARN: time-boxed random
  inputs are weaker than the tests under sanitizers. CIFuzz and ClusterFuzzLite are known from their documentation:
  they build and run the fuzzers under sanitizers in their `language` (C and C++ by default), and run no formatter,
  linter, test suite or warning flags. Their build script (`google/oss-fuzz/projects/<name>/`, `.clusterfuzzlite/`)
  is outside configuration where it is not in the repository; uncached, only `sanitizers` and `fuzz-testing` reach
  is UNKNOWN.
- Schedule-only fuzzing is after merge: WARN for `sanitizers` on both counts.
- **Per sanitizer, not per platform:** each sanitizer asked runs on at least one OS/compiler combination; which one
  does not matter. A toolchain that can't run a sanitizer (MSVC: no UBSan or TSan; MinGW; AVR, bare-metal) is never
  asked for it, and a note says so.
- **Platform-only code** (sources the build files add under a platform condition): a sanitizer its toolchain supports
  but no run reaches is missed (reach FAIL, its lines alone); reached, the rest is asked only where its toolchain
  supports it (WARN if supported and not run); no sanitizer on its toolchain: SKIP for that code, saying so. Code only
  another platform (FreeBSD, bare metal) builds, which no CI job runs on, is UNKNOWN: its toolchain is not known.
  `#ifdef` blocks in shared files are judged with the shared code.
- **`ci-build-types`:** core: every OS/compiler combination builds Debug and Release. Rest: each sanitizer that runs,
  runs in an unoptimized and in an optimized build, somewhere: each finds bugs the other misses. Optimized is read
  from the optimization flags where the build sets them, else the build type (Release, RelWithDebInfo, MinSizeRel).
  No sanitizer at all is `sanitizers`' FAIL alone. A job's sanitizers come from the build facts for its OS, compiler
  and options.

### Build files

- CMake formatting: gersemi; cmake-format (unmaintained) is WARN. CMake static analysis: cmakelint; cmake-lint
  (from cmakelang) is WARN.

### Data files

- `data-wellformed` tools to name: check-json/check-yaml/check-toml, yamllint, taplo check, xmllint.
- A tool CI runs parses its own settings files on every run, a CI linter's included (zizmor's `.github/zizmor.yml`,
  #944).
- `schema-validation` applies to data files with a published schema: a filename table from SchemaStore's catalog in
  the policy files (`dependabot.yml`, `.pre-commit-config.yaml`, `CITATION.cff`, `codecov.yml`, `vcpkg.json`,
  `CMakePresets.json`, `package.json`, `tsconfig.json`, ...). CI validates them with `check-jsonschema
  --builtin-schema` or a SchemaStore schema; the FAIL names files and command. Workflow files stay with `ci-lint`.

### Dockerfiles

Judged like any other code (2026-12-14):

- `data-wellformed`: CI parses each Dockerfile (`docker build`, `docker build --check`, hadolint); parsing today with
  nothing in CI is FAIL, as for JSON and YAML.
- `static-analysis`: hadolint, `docker build --check`, checkov, `trivy config`, KICS, reaching every Dockerfile.
  `warnings-as-errors`: the linter fails on any finding (hadolint's default; `--failure-threshold error` or
  `--no-fail` is weaker), as for shellcheck. Any of the linters above counts: checkov and KICS fail on findings
  unless told not to (`--soft-fail`, `--ignore-on-exit results`), `trivy config` only with `--exit-code 1` (#906).
- Shell strict mode for `RUN`, which runs `/bin/sh -c`: the commands stop on the first failure (`set -e`, or one
  command or an `&&` chain), else FAIL. A pipe without `pipefail` is left to `static-analysis` (hadolint's DL4006),
  which must fail on any finding; a project linting with another tool is not asked it.
- Base images pinned as actions are: no tag or `:latest` FAIL, a version tag WARN, a digest PASS; and
  `dependency-updates` asks Dependabot's or Renovate's `docker` ecosystem to cover each Dockerfile's directory. A
  global `ARG`'s default fills the image in; a tag or name only a build argument gives (an `ARG` with no default)
  is FAIL, written as it stands (#753).
- `.dockerignore` is a property, as `vcs-ignore` is: missing, FAIL.
- `tests-run`: core, CI builds the image before merge; rest, something uses it (container-structure-test, goss, or
  the project's build and tests inside it, `devcontainers/ci`). Built only, WARN.
- `code-formatting`: not asked; no established formatter (`dockerfmt` is too young).

### Tools the pages don't name

- `standard` is a JavaScript linter and formatter. `golangci-lint run` with its default linters runs govet and
  staticcheck. covdefaults turns on branch coverage.
- Security scanning (CodeQL) is not `static-analysis`.
- Formal verifiers (CBMC, Kani, Frama-C, ESBMC, Prusti, Verus, Creusot, gnatprove, Dafny, TLA+) run before merge
  are a `static-analysis` tool family, earning its extra credit, and a "You could also use" suggestion where the
  language has one. A proof never stands in for tests or coverage (#501).

## Open questions

None.

## Decision log

- 2026-12-05: Rules agreed: the ladder; product and auxiliary code; per-language verdicts; shell; job timing.
- 2026-12-05: Partial reach judged with no size threshold; test data recognised by known layouts, exact names only.
- 2026-12-05: Code the host's build compiles passes `tests-run` on the host's tests; coverage, sanitizers still asked.
- 2026-12-05: Data files: `data-wellformed` on the ladder; `schema-validation` by SchemaStore filename table.
- 2026-12-05: Rule 13, discovery: every checkable file gets a verdict; optional tools suggested, unscored.
- 2026-12-05: Rule 14, unknowns are contained to the languages their job is known to build.
- 2026-12-06: Every `.ps1` is asked strict mode, shebang or not.
- 2026-12-06: Outside reusable workflows never trusted by name or owner; `with:` inputs decide what they hide.
- 2026-12-06: Vitest typecheck is `type-checking` for the units holding the selected test files.
- 2026-12-06: A variable assigned a program lookup stands for the program.
- 2026-12-06: Rule 16: host-run CI is assumed to run; CI needing outside setup must show evidence.
- 2026-12-06: `pull_request_target` trial (decided 2026-12-08).
- 2026-12-07: Units and languages are one grid; worst-of in both views; named "unit".
- 2026-12-07: Make target with no rule naming a checked-in file is regeneration (for now).
- 2026-12-07: Outside workflows and actions are judged from a `--fetch` cache; supersedes the question-4 relabelling.
- 2026-12-07 (A): Background jobs can fail CI only through a checked `wait` on the recorded `$!`.
- 2026-12-07 (A+B): Shell tests against known-unset or literal values are evaluated.
- 2026-12-07 (C): Private outside workflows stay UNKNOWN; a local `--workflow-source` is the next step if needed.
- 2026-12-07: Units with no tests skip coverage, sanitizers, mutation. Reversed 2026-12-08.
- 2026-12-08: A FAIL's score keeps the share that has a gate.
- 2026-12-08: An uncached outside workflow hides only checks short of PASS, in its job's languages; ground truth reads
  the `--fetch` cache.
- 2026-12-08: Docs generators met get rows (Rspress, Writerside, Doxygen, gi-docgen, Maven site); code the site's
  configuration names is the site's.
- 2026-12-08: Fuzz harnesses are tests; their running is `fuzz-testing`'s, not `tests-run`'s.
- 2026-12-08: Platform-only code no CI job targets is missed (reach FAIL).
- 2026-12-08: A suppression breaches the silenced tool's check; a reason suffices where the syntax can't name a rule;
  formatter regions need no reason.
- 2026-12-08: Cores for C#, F#, JVM, Rust, Python; warnings-as-errors rest is all warnings; clippy,
  `EnforceCodeStyleInBuild`, Python errors moved to their own checks.
- 2026-12-08: Languages with no page listed as not judged; pages for Meson, Perl, Cython; Objective-C under C/C++;
  dev-environment files stay product.
- 2026-12-08: The strongest tool wins, per file; check is worst across files; suppressions count against the strongest
  tool.
- 2026-12-08: One CI provider table: host-run needs no proof; setup elsewhere needs a badge or history, never its config
  (pre-commit.ci `ci:` included); each runs at its own default trigger, checked in its docs (all before merge, Read the
  Docs included); outside triggers UNKNOWN.
- 2026-12-08: The repository file gains `[vendored]`: path = upstream; not judged, still committed third-party code.
- 2026-12-08: One file out of conformance or out of reach is FAIL; a clean tree with no gate is FAIL.
- 2026-12-08: Evidence beats configuration.
- 2026-12-08: Unreached code is FAIL whether a unit or a folder (a folder was WARN); partial reach FAIL (was WARN).
- 2026-12-08: Strict mode judged per script by the core rule, and per unit (was across the language's scripts).
- 2026-12-08: Content checks judged per unit (were by share across the language's files).
- 2026-12-08 (A and X): `tests-run` judged by which test files runs select, read literally.
- 2026-12-08: `dependency-updates` with something not updated is FAIL (was WARN).
- 2026-12-08: UBSan alone is WARN, like Valgrind alone.
- 2026-12-08 (B): Fuzzers under sanitizers before merge are sanitizer runs: built units WARN, unbuilt FAIL.
- 2026-12-08: Unparsed data files FAIL (was WARN); unchecked file kinds FAIL (was at least WARN); unvalidated
  schema files FAIL (some was WARN).
- 2026-12-08: pylint's `doc/data/messages/*/bad.py` fails until named (was WARN).
- 2026-12-08 (A): An unknown hides a check only if what it might run could change that check's status.
- 2026-12-08: Units with no tests FAIL coverage, sanitizers and mutation testing: skipping rewarded having no tests.
- 2026-12-08 (B): Other languages: every language asked every check; valve is naming auxiliary code in the
  repository file. Supersedes plan #552's "judged for containment and hygiene".
- 2026-12-08 (B): Status and score: FAIL keeps its reached share, uncapped; flat 0.5 WARN (per-kind weights a
  possible follow-up).
- 2026-12-08 (B): Auxiliary by default: only tests; hidden service folders are product.
- 2026-12-08 (B): The documentation site stays an automatic reduced tier beside tests.
- 2026-12-08 (B): Partial flags: core and rest per check. (A): any one sanitizer is the core. (A): the principle
  for every other language.
- 2026-12-08 (B): Outside services: one rule, evidence or UNKNOWN. Supersedes rule 15 and part of rule 16.
- 2026-12-08 (A): `pull_request_target` is a gate only when the job checks out the pull request's code.
- 2026-12-08 (A): Properties are a fourth kind of check; `docs/checks.md` "warns otherwise" lines to be corrected.
- 2026-12-08 (A): Unrecognised test data fails until named; files or directories, exact paths.
- 2026-12-08 (B): Valve on the command line is for trying things; a scored result uses the repository file.
- 2026-12-08 (B): Inline suppressions allowed only when named and reasoned.
- 2026-12-08 (A): Rules switched off for paths in configuration are suppressions; excluded paths are missed code.
- 2026-12-08 (A): Sanitizer rest is the language's standard set (C/C++ memory plus UBSan; Go `-race`; Rust Miri).
- 2026-12-08: Unsafe Rust is a suppression of the compiler's checks: each use needs a reason (`// SAFETY:`); issue #661.
- 2026-12-08 (A): Sonar by setup: scanner waiting for the gate WARN; upload only FAIL; automatic analysis an outside
  service.
- 2026-12-08 (B): Strict mode is not an evidence breach; it is judged directly by the core rule.
- 2026-12-08 (A): Property cores: license declared; own SECURITY.md; any badge; single settings have no rest.
- 2026-12-08 (A): A tag-only run is after merge (WARN), like a schedule; frequency is not judged.
- 2026-12-08 (A): `ci-current` on an unproven outside CI service is UNKNOWN (an error unless `--allow-unknown`).
- 2026-12-08 (A): An unproven outside service as the only CI makes `ci-present` UNKNOWN (was PASS).
- 2026-12-08 (A): PowerShell with `Stop` but no `Set-StrictMode` is WARN (core without the rest).
- 2026-12-08: The repository file is `.emptyproof.toml`: `[auxiliary]` and `[test-data]`, path = reason.
- 2026-12-08: Docs-site code isn't asked `tests-run` or `coverage` (SKIP); a SKIP names what it saw when worth a look.
- 2026-12-08: Python warnings reach is any CI run of the code; code nothing runs is missed (FAIL), like code nothing
  compiles.
- 2026-12-08: Fix mode counts when the fix fails the job or lands in the change; otherwise a formatter is FAIL, a linter
  WARN.
- 2026-12-08: A unit with no tests stays FAIL however small; examples are named `[auxiliary]`, and the message says so.
- 2026-12-08: A reason may be a comment on the same line or the line above in every language, own syntax or not.
- 2026-12-08: Configuration extended or inherited from outside is treated as outside workflows; a tool's built-in
  presets are the tool's.
- 2026-12-08: GitHub's own actions are known by name, not by owner; `github-script` starting programs is unknown; Kokoro
  is a provider with an outside trigger.
- 2026-12-08: Test files a test runner's configuration keeps out of collection are test data, listed with the setting;
  other exclude settings still declare nothing.
- 2026-12-08: Templates are product in their target language, reached by being instantiated and checked; untested
  templates are missed.
- 2026-12-08: Declaration files (`.d.ts`, `.pyi`) skip coverage and sanitizers; their tests are type tests.
- 2026-12-08: Proc-macro crates and build scripts skip sanitizers; other checks as usual.
- 2026-12-08: Container images that run checks are outside code, fetched by their OCI source and revision labels, never
  their layers.
- 2026-12-08: `--fetch` fetches from any public host CI names, and an action whole with the files it runs.
- 2026-12-09: CodeQL `autobuild` is read as the build its documented order picks; nothing for interpreted languages.
- 2026-12-09: Python warnings-as-errors is asked, reaching the code that runs with it; an unknown never lifts a FAIL
  resting on the repository or a known gate.
- 2026-12-09: CIFuzz and ClusterFuzzLite are known from their documentation; only their fuzz build is outside
  configuration.
- 2026-12-09: Crates only build-time code depends on are build-time; job containers aren't check images; lone
  declarations need type tests; doc comments are reasons; platform-only test excludes aren't test data; generator
  templates are the generator's source; site code includes what its build loads, displayed snippets are product.
- 2026-12-09: A `github-script` call with a literal program and arguments is read as that command; computed calls stay
  unknown.
- 2026-12-09: A configuration CI never tests doesn't exist for judging: a flag behind an option CI never turns on is
  FAIL, not WARN (upstream #588).
- 2026-12-09: Coverage needs enforcing: measured with no threshold that fails CI is report-only, FAIL (upstream #453).
- 2026-12-10: A run weaker than enforcing is WARN, alike for fix mode, an unmaintained tool and a tool that fails
  only on new findings (Differential ShellCheck).
- 2026-12-10: A limit configured but not run is FAIL, like any check nothing runs.
- 2026-12-10: Scala Steward, which cannot wait before adopting a release, is WARN, like any updater without a
  cooldown.
- 2026-12-10: `data-wellformed` is judged per unit (section 1), as content checks are.
- 2026-12-11: An `unsafe` without a reason breaches `compiler-warnings` (#661).
- 2026-12-11: An `unsafe fn` or `unsafe trait` may give its reason in a `# Safety` doc section (#661).
- 2026-12-11: Threaded C, C++ and Objective-C need TSan in the sanitizer rest, read from the build files; Rust gets a
  note while its TSan is nightly only (#660).
- 2026-12-11: Test-idiom rules switched off for test paths cost nothing, from a policy table (#558).
- 2026-12-11: Enforced MC/DC or path coverage earns extra credit on the coverage slot (#511).
- 2026-12-11: Formal verifiers are a `static-analysis` tool family; proofs don't replace tests or coverage (#501).
- 2026-12-11: A setting behind a guard or opt-in CI never meets is absent (the #588 rule); unsettled is UNKNOWN (#589).
- 2026-12-11: A job skipped by same-workflow change detection runs before merge (#542, plan of 2026-12-02).
- 2026-12-11: `fuzz-testing` rest is a kept corpus or continuous fuzzing; targets alone warn (#557).
- 2026-12-11: Mutation skip markers are suppressions; equivalent mutants are the legitimate case, so each needs a
  reason.
- 2026-12-11: A SARIF upload a pull request's code-scanning check reads is WARN; uploaded only after merge, GitLab
  SAST, and scanners exiting 0 without an upload are report-only, FAIL (#562).
- 2026-12-11: A setting counts where the build applies it: per target through the build's own scoping, a unit when
  every target compiling its code gets it.
- 2026-12-14: Sanitizers are judged per sanitizer, not per platform; `ci-build-types` asks each running sanitizer
  in an unoptimized and an optimized build (WARN); platform-only code no supported sanitizer reaches is reach FAIL
  (#679).
- 2026-12-14: Dockerfiles are judged like other code: parsed and linted in CI, `RUN` strict mode, pinned and updated
  base images, `.dockerignore`, and built (core) and used (rest) before merge; no formatting check yet.
- 2026-12-14 (B): `RUN` strict mode is the core only; pipefail is the linter's (DL4006), as no linter checks the core.
  Shell scripts keep the rest (shellcheck checks neither), and the code now follows the core rule: `-e` present, rest
  missing, WARN (#688).
- 2026-12-16: A thread marker asks for TSan only where its condition allows a toolchain that can run it (#709).
- 2026-12-17: A comment above an unbroken run of directives, attributes or annotations gives the reason of each
  suppression in the run; the line above alone was too strict for `// why`, `#ifdef`, `#pragma push`, `disable` (#711).
- 2026-12-17: A source list not read leaves the files it may compile UNKNOWN, not unsaid; an entry with a literal file
  name is read (#717).
- 2026-12-17: A target listing only files that are not the project's own compiles none of the project; it was taken
  to compile every file below its directory, so a dependency built from source hid every warning flag (#726).
- 2026-12-17: `unittests/` and `e2e/` are test directories: the corpus has them in 9 projects, tests each time.
  `unittest/` and `gtest/` are not: they name the framework as often (its toolchain, a bundled copy) (#720).
- 2026-12-17: `dependency-audit` is skipped for a language whose unit declares no dependency for a package manager
  the validator knows, and what a manager installs (`vendor/`, the gems, `node_modules/`) is to be ignored only
  where its manifest is. One script with no manifest failed the first and warned the second (#722).
- 2026-12-17: A job that only handles files and publishes what another job built is no build platform; it was
  counted as a C++ build with the runner's default compiler (#724).
- 2026-12-17: decent_ci is a known CI: its files at the root (`.decent_ci.yaml`, `.decent_ci-<OS>.yaml`) are
  recognised, not read, and it needs evidence that it runs, as every CI set up outside the repository does. The
  plan adds no new CI service; the maintainer allowed this one, because projects in use build with it (#719).
- 2026-12-17: A fix-and-commit job is judged by the fix-mode rule as written, with no new rule: the fix counts where
  the files show it lands in the change, or where the commit step's push cannot work and so fails the job; the result
  then says the fixes do not land. `DoozyX/clang-format-lint-action` with `inplace` rewrites the files and checks
  nothing (#728).
- 2026-12-17: CodeQL counts for the languages its `init` step names, not for every language it can read: seasocks
  names `cpp, actions`, and its JavaScript and Python were said to be scanned (#733).
- 2026-12-19: One model for status and score: each line's value is the product of its causes (when it runs, core
  and rest, tool) times the tool's strength; the status is the worst line, the score the mean. The flat WARN credit
  and the strength cliff go (#930). The rules above change as each part lands: #929-#939.
- 2026-12-19: UNKNOWN replaces ERROR and ranks below FAIL: a defect the repository shows is FAIL whatever is unknown;
  an unknown that could add a gate lifts an absence FAIL or a rest WARN; one that could weaken what was found lowers
  PASS or WARN (#929).
- 2026-12-19: Every WARN and FAIL cause is a row of one cause table; a tool below `covered` strength is turned down,
  a WARN (#931).
- 2026-12-19: A suppression counts once: breaching, its file's lines fill nothing; allowed, it lowers strength. A
  FAIL keeps the lines where every requirement holds at once (#932).
- 2026-12-19: Findings fill by their own items; status-badges becomes a note with no status (#933).
- 2026-12-19: Auxiliary code's FAIL is a FAIL at half weight; a recorded tier selection limits the exit to product
  code (#934).
- 2026-12-19: In place is PASS or SKIP; `--strict` and `--require` judge by status; `--skip` and `--only` are
  recorded like `--exclude` (#935).
- 2026-12-19: Five general rules settle the open questions; each section's cases are instances (#917 and 22 more):
  - a run whose exit status cannot fail the job is on the can't-fail rung (`|| true`, `wait … || true`, valgrind or
    cppcheck without `--error-exitcode`);
  - a condition (CMake `option()` or boolean cache variable, Automake `if`, preset, environment guard, shell test)
    counts by what CI sets, else its default; neither read, the unknown rule decides;
  - the project's code is wherever the job checks the change out (a `git fetch` or `git checkout` of it included) or
    builds it, not a fixed path;
  - a job, run or tool counts by what it is known to do: a job is a platform when it builds or tests, a run reaches
    the paths it names, anything not read falls to the unknown rule;
  - a result names each item once, with every language it concerns, and names its language whenever the project has
    more than one.
- 2026-12-19: A suppression counts once (#932, #875): one that breaches zeroes its file's lines and costs no
  strength; allowed ones weaken the tool as before. A FAIL keeps the lines where every requirement holds at once.
- 2026-12-20: Causes come from one table (`policy/causes.toml`). Without CI, the local checks run by hand: their
  gates FAIL on the by-hand rung; the entry level, where failures warned (upstream #384), is dropped (#931).
- 2026-12-20: Every check is scored `full` or `penalty` (`[scored]`, #933). A penalty check that finds defects fills
  the share of its items without one, not 0. Badges are no gate: shown in "About the project", not a check.
- 2026-12-20: The tool-reach checks emit their real line histogram (#937): each file takes the causes of the
  strongest tool reaching it, so code a core-only run reaches only after merge is worth 0.25, not 0.5, and the
  losses book after-merge and absent lines apart.
- 2026-12-21: A setting the build applies to some targets counts for their files; the lines of a file a target
  compiles without it are absent (#938), where before the unit failed whole.
- 2026-12-21: The content checks (strict mode, data-wellformed, schema-validation, dependency-updates) give each
  script, file or manifest its own cause, each one item (#939): a core-only script beside a failing one fills as
  core-only, not whole.
- 2026-12-25: Section 3 gains a table of each role by check (#718), as settled on 2026-12-19: auxiliary code (tests,
  the site's, named) is asked the seven checks of `[tiers.auxiliary]`, `data-wellformed` included, at half weight;
  examples are product; an `add_test` registers a test, `examples/` included. No decision is reversed: the site
  bullet, which asked the site's code every check, now matches "the documentation site stays an automatic reduced
  tier" (2026-12-08). #714 brings the code to it.
- 2026-12-25: The failsafe measures code in lines and data in files, each against its own kind, named code together;
  a unit with none of the product's is measured against the repository's. Build files and notebooks' code cells are
  code; lock files, like generated code, are not counted. The report names each unit it makes product (#714).
- 2026-12-27: decent_ci's files are read (#779; the user's decision of this date, replacing 2026-12-19's): each
  `compilers` entry is a job on the OS its file's name gives (the shared file's on each OS whose file adds none, on an
  OS not known when no OS file is there, with that OS file's settings over its own), running what decent_ci's code
  runs for it, each line in its own `sh -c` (CMake configure, build and CTest; lcov with `coverage_warn_limit`;
  cppcheck; a `custom_check`'s commands). Its tests pass with failures down to `test_warn_limit` (default 90%; a
  value not a number is not read, so they are unknown), so they count but warn; cppcheck and custom checks fail only
  on findings of type error.
- 2026-12-27: `ci-present` reads when CI runs, as section 5 does for gates: CI whose every step runs only after merge
  warns, only by hand fails (#917). A workflow run only on comments, issues or pull request activity that changes no
  code runs by hand; a step that cannot fail keeps its reason and still runs when its workflow does.
  What is not read there hides no gate, but may hide a step: a placeholder with one is unknown (#973).
- 2026-12-27: Cargo configuration in a `.cargo` folder below the root counts for the packages below that folder
  when CI compiles with cargo there or below (#968), as Cargo reads it from where it runs and above; the root's
  counts for every run. The practices are judged by what reaches each package, not run by run, so this is a known
  limit: with `cd one && cargo check` and a root `cargo build`, the root build counts `one/.cargo/` though it never
  reads it.
- 2026-12-27: A Codecov or Coveralls badge with no upload to its service in CI shows nothing of the project, and
  "About the project" says so, as for a CI badge with no configuration (#723). Services that read the repository
  (SonarCloud, Codacy, Scorecard, ...) need no upload. Badges stay unscored (#933).

- 2026-12-29: A build file whose build system needs code it builds, and has none in its directory or below, is
  not that build system's: a go.mod with no `.go` file makes no Go project (#980). A documentation site's
  dependencies are #987's.
- 2026-12-29: A shell function runs where it is called, never where it is defined (#804): its last command gives the
  call its status, under the call's operator, `||` and `set -e`, and its body has the call's words as `$1`, `$@`
  (`${1:-x}` takes its default; a `shift` drops them). A sourced script's functions are the caller's; a new shell (`bash
  x.sh`) has none. A function never called runs nothing, unless something may call it unseen: a word names it (`trap f
  EXIT`, `time f`, `eval f`, `export -f f`, a loop over names), or a command is named only at run time (`"$@"`,
  `"cmd_$1"`). Its body then counts as run, where it is defined (a sourced one: at that command). Calls nest within
  `SHELL_COMPOUNDS` with compound commands; a deeper call stays a command, and the limit is noted. A script follows
  `calls_followed` calls at most (policy/limits.toml), as does a shell across the scripts it sources; past them a call
  stays a command, and the limit is noted. Items a CI runs in one shell share its functions, sourced or defined: a
  GitLab job's `before_script` and `script` (its `after_script` is a shell of its own), a Travis job, an AppVeyor
  build's `sh:` lines. A GitHub step, an Azure or CircleCI step and each Read the Docs command are shells of their own.
- 2026-12-29: What a site's build copies or loads is the site's code (#979): Hugo's `static/`, `assets/` and `themes/`
  (beside `config/` where its configuration is `config/<environment>/hugo.toml`), Docusaurus's `static/`, Jekyll's
  `assets/`, VitePress's `public/`, mdBook's `theme/` (with a file in them), and MkDocs `extra_javascript`. A site that
  is all the repository's code is still product by the failsafe.
- 2026-12-29: A CMake cache variable whose default is a true or false constant (`set(X OFF CACHE BOOL "")`) is the
  switch an `option()` is (#996): what is behind it counts where a CI configure sets it so, else by its default (on if
  any of several is). A cache variable holding other text is no switch.
- 2026-12-29: mutant_strain is a mutation tool for C and C++ (#981): `mutant_strain run` is its run, a `--threshold`
  above 0 its gate on survivors (report-only without one), and `--since <ref>` its run on the changes only.
