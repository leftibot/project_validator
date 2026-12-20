# project_validator

[![ci](https://github.com/cpp-best-practices/project_validator/actions/workflows/ci.yml/badge.svg)](https://github.com/cpp-best-practices/project_validator/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/cpp-best-practices/project_validator/graph/badge.svg)](https://codecov.io/gh/cpp-best-practices/project_validator)

project_validator scores how well a project's engineering practices are actually enforced — tests, analysis,
formatting, coverage, dependency checks — by reading its build, CI and tool configuration. It is strict and hard to
game, so it can hold people and LLM agents to a real bar: comparing two commits shows exactly what a change weakened.

Its goals:

- **Strict.** Few projects score well at first; the bar is real engineering practice.
- **Meaningful and actionable.** Every point lost names what to do next.
- **Hard to game.** A tool counts only if CI runs it on the product's code and it can fail the build; rules turned
  off, suppressions and exclusions subtract.
- **Judges only the files presented.** It never runs the project's code and needs no token or network.
- **Keeps LLMs (and people) in check.** Comparing the scores of two commits shows what a change weakened.
- **Every language counts.** Each language in the repository is judged, weighted by its share of the product.
- **For humans too.** Terminal, TUI and HTML views.

## Installing

```sh
pipx install project_validator          # or: python3 -m pip install project_validator
pipx install "project_validator[all]"   # with the console report (rich) and the TUI (textual)
```

A checkout runs as `python3 -m project_validator` with Python 3.12+, PyYAML and pathspec
([Requirements](docs/usage.md#requirements)). Or [run it in your
browser](https://cpp-best-practices.github.io/project_validator/app/).

## Running

```sh
project_validator path/to/project                    # the report, in the terminal
project_validator --html report.html path/to/project # the HTML report, one file
project_validator --explain coverage                 # what a check asks, and why
project_validator --min-completeness 60 . || [ $? -eq 1 ] # in CI: pass with failing checks, not below 60%
```

Each check passes, warns, fails, is unknown (something that decides it could not be read) or is skipped (it does not
apply). The score is the share of the applicable quality gates in place. The report lists where points are lost and
the next steps, most valuable first. Exit codes: `0` all passed, `1` a check failed or is unknown, `2` usage error, `3`
a score floor was missed (whether or not a check also failed).

## Documentation

Also at [cpp-best-practices.github.io/project_validator](https://cpp-best-practices.github.io/project_validator/).

- Using it: [Usage](docs/usage.md), [Fixing findings](docs/fixing.md), [Checks](docs/checks.md),
  [the rules](docs/rules.md), [what the reader settles](docs/reading.md), [the score](docs/score.md),
  [the ecosystem pages](docs/ecosystems),
  [Project reports](project_reports/README.md).
- Changing it: [CONTRIBUTING.md](CONTRIBUTING.md), [the architecture](docs/architecture.md),
  [Writing a plugin](docs/plugins.md).

## Stability

At 0.x, results change with every release. A flag is removed only after a release that deprecates it; the command's old
name, `project-validator`, still runs for one release. Each JSON output has a `version` and a schema in
[`project_validator/schemas`](project_validator/schemas); format changes are in [CHANGELOG.md](CHANGELOG.md). The
score's `version` changes whenever the same results would score differently.
