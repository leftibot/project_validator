# Usage

`project_validator --help` lists every option; these are the ones most runs need. To act on a report: [Fixing
findings](fixing.md).

## Requirements

- Python 3.12+, [PyYAML](https://pyyaml.org/) 6.0+ and [pathspec](https://github.com/cpburnz/python-pathspec) 0.12+
  (`python3-yaml`, `python3-pathspec` on Ubuntu). A checkout then runs as `python3 -m project_validator <path>`.
- Optional: [rich](https://github.com/Textualize/rich) 13.0+ for the console report (`project_validator[pretty]`),
  [textual](https://github.com/Textualize/textual) for the TUI (`[tui]`; `[all]` for both).

## What you see

| View | How | Shows |
| --- | --- | --- |
| Console report | on a terminal, with rich | the score, what was detected, "About the project" (shown, never judged: the README's badges, ...), the results by category, where points are lost, the next steps |
| Plain text | CI logs, or without rich | the detection, then one `[STATUS] check: message` line per check |
| HTML report | `--html FILE` | one self-contained file: all of the above, a matrix of checks by language, a view per language, and a searchable browser of every fact read |
| TUI | `--tui`, with textual | the same as a tree |

## Options

`project_validator --help` describes each option. By task:

| To | Use |
| --- | --- |
| choose the output | `--format`, `--html`, `--tui`, `--score`, `--verbose`, `--color` |
| learn about the checks | `--explain CHECK`, `--list`, `--support-matrix` |
| choose what is judged | `--only`, `--skip`, `--exclude`, `--auxiliary`, `--primary`, `--local-checks`, `--max-file-size`, `--allow-official-tags` |
| gate CI | `--strict`, `--require`, `--require-tier`, `--min-completeness` ([gates](score.md#gates)); `--compare`, `--no-regression` ([since an earlier score](score.md#since-an-earlier-score)) |
| choose what is read | `--allow-unknown`, `--plugin-dir` ([plugins](plugins.md)) |
| see the validator's own view | `--map`, `--facts`, `--answers` ([the architecture](architecture.md)) |

What `--help` leaves out:

- **Product and auxiliary code.** Every source outside vendored directories is the product's, except a language found
  only in a few stray files (at most 3, under 2% of the product's lines, none in a source folder or declared by a build
  file); `--primary` naming it keeps it the product's. `--auxiliary` code is still judged, labelled `(auxiliary: tooling)`,
  and weighs half in the score; its FAIL is a FAIL. `--require-tier core` decides the exit by product code alone.
- **The repository file,** `.project_validator.toml`, is where the project names its auxiliary code, test data and
  vendored code: exact files or directories, each with a reason (for vendored code, its upstream), no wildcards. Test
  data and vendored code are not judged; vendored code counts as committed third-party code. The report, the ledger and
  the score list every entry; `--auxiliary`, `--primary` and `--exclude` are for trying things, marked as given on the
  command line, and `--compare` refuses runs whose lists differ.

  ```toml
  [auxiliary]
  "tools/gen" = "code generator run by hand"
  [test-data]
  "doc/data/messages" = "rule examples, deliberately bad"
  [vendored]
  "lib/models/dav.js" = "copy of tsdav 2.0.3"
  ```

- **Without CI**, the local checks are read as the pipeline: the script `--local-checks` names, else each of `check.sh`,
  `check`, `check.ps1` or `check.py` (at the root or in `scripts/`, `tools/` or `bin/`), a `check` target of make or
  just, a `check` script of `package.json` or `composer.json`, and pre-commit's hooks. What they run runs only by
  hand, so each gate it would be fails on the by-hand rung, naming the run.
- **Unknown answers.** An answer that depends on something unread is `UNKNOWN`: a gap in the validator, not a finding
  about the project. `--allow-unknown` judges by what could be read. A manifest or task file that does not parse is
  unknown, never empty: its tasks, scripts and test command may be what CI runs.
- **Other repositories' workflows and actions** are not read: a job that calls another repository's reusable
  workflow, or only an action the validator does not know, is unknown.
- **Exit codes:** `0` everything passed, `1` a check failed or is unknown, `2` usage error, `3` a score floor
  (`--require`, `--min-completeness`) was missed, whether or not a check also failed.
- **Same output every run.** Two runs of one commit print the same bytes in every format: no timings, clock or
  absolute paths. Timings show only in the progress on stderr and in the TUI.

## JSON outputs

Every JSON output (`--format json`, `--map`, `--facts`, `--answers`, and `--list` or `--support-matrix` with `--format
json`) is an envelope naming its format and version, `{"format": "results", "version": "10", "results": [...]}`, with a
JSON Schema in `project_validator/schemas`. In `results`, each check, place and next step has a stable `id`, and each
detail the `file` and `line` it is about ([Ids and locations](architecture.md#ids-and-locations)); `about` holds what is
shown without being judged.
