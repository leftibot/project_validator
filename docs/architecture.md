# Architecture

Knowing how to read a build system, a tool or a CI configuration is kept apart from deciding what a well-run project
needs:

```text
files ──► readers/extractors ──► facts ──► questions ──► answers ──► policy ──► checks ──► score ──► views
```

`--facts`, `--answers` and `--map` print the layers below the checks. Paths below are under `project_validator/`.

## Rules

- **Files are read, never run.** Build files, CI configuration and scripts are parsed and evaluated as their tools
  would.
- **Readers are hand-written** (CMake, Meson, shell, GitHub expressions, ...); Python's `ast` reads Python-syntax files.
  No tree-sitter.
- **Unknown is not "no".** What could not be read is a fact too. An answer that depends on it is `unknown`, which a
  policy turns into an `ERROR` unless `--allow-unknown`.
- **Policy values live in data**: weights, key lists, thresholds and inert actions are TOML files in `policy/`, never
  constants in code. A project cannot override them. `tests/test_architecture.py` enforces it for `policy/`,
  `questions/` and `checks/`; `policy/allowed_constants.toml` names the constants that stay (display limits, the
  code's own names).
- **Checks name no language or tool.** A check is a question and a policy; languages and tools live in profiles and
  shared tool modules, and are found, never listed (`tests/test_architecture.py` enforces the imports).
- **Policies read answers**, never files or facts.

## The run

1. **Discovery** (`plugins.py`): checks (`checks/`), CI providers (`ci/`), ecosystems (`ecosystems/`) and a
   `--plugin-dir`'s modules are found, not listed.
2. **Extraction**, once (`extraction.py`): extractors run in fixed stages. One that raises fails the run.
3. **Checks** (`runner.py`, `judging.py`): each check asks its question per ecosystem and unit and judges the answers.
4. **Score** (`score.py`, `losses.py`) and **views** (`views/`, `cli.py`), all rendered from one `Analysis`.

## Extractors

An extractor reads one kind of thing and records facts. Adding a language, build system, tool or CI provider means
adding extractors; nothing else changes. Components (tools, settings readers, expanders, questions, practices) are
module-level values found by kind (`components.py`).

| Kind | Reads |
| --- | --- |
| CI provider (`ci/`) | jobs (one per matrix combination), their OS, toolchains and environment, the commands each step runs |
| Command expander (`facts/expansion.py`) | what a command runs in turn: package scripts, make targets, pre-commit hooks, shell scripts, launchers (`npx`, `uv run`) |
| Build system (`build_systems/`) | languages built, settings and the builds they apply to, build types, test runners |
| Tool (`facts/tools.py`, `tools/`) | a tool's runs and configuration: what it measures or enforces, for which files |
| Settings reader (`facts/settings.py`) | one tool's settings, from its default files and those CI commands name |
| Structure (`facts/structure.py`) | source files by language, data formats, units and roles |

## Facts

A fact is a typed, immutable record (`facts/`) with a subject, a scope (languages, files, CI jobs), its origin (the
file, job, step and command it came through) and its confidence. Commands are split into arguments and claimed by
program and subcommand (`facts/arguments.py`), never by searching a line for a flag.

- **Unknowns.** An `Unknown` says what it may hide (`jobs`, a job's `commands`, `matrix` values, named tools'
  `settings`), so a question counts only the unknowns that matter to it. A command that runs only under a secret or
  repository variable is unknown.
- **CI conditions** (`Command.requires`). A GitHub `if:` left unknown either rests on the run alone (event, branch,
  outputs) and holds in some runs, or on what the checkout does not show (a secret, a repository variable,
  `hashFiles()`), which the command then requires (`ci/github_expressions.py`). An unset `env.X` is empty unless an
  earlier step may write it to `$GITHUB_ENV`. GitLab `rules:` and `only:`/`except:` are settled the same way
  (`ci/gitlab_rules.py`). A makefile is read in a GitHub job's environment, which is all the job sets
  (`whole_environment`).
- **Command expansion** (`facts/expansion.py`). Launchers (`tools/wrappers.py`) and `docker run` or `podman run`
  (`tools/unread_runners.py`) yield the command they run; a directory a container's command moves to by an absolute
  path is the container's. A script's variables are substituted where every assignment reaching the command is known,
  and `"$@"` is what the script was run with (`facts/shell_values.py`); a variable of several values makes a command
  for each, up to `policy/limits.toml`'s `most_values`.
- **Build conditions.** A `Condition` (`facts/conditions.py`) is a set of builds (compiler, platform, configuration,
  language). CMake, Meson and Autotools are evaluated along every branch, so a flag under `if(MSVC)` applies to MSVC
  builds only.
- **Units and roles.** A unit is the outermost directory with a build system's files, or a workspace member. Every file
  has a role (`product`, `test`, `example`, `docs`, `tooling`, `benchmark`, `template`, `vendored`) from its directories
  (`facts/roles.py`, `facts/auxiliary.py`).
- **Inert and advisory runs.** A command that checks nothing is an `InertRun`; one whose failure cannot fail CI is
  advisory (`policy/inert_commands.toml`, `policy/placeholders.toml`). A job is a build platform only when it builds,
  compiles or tests, or runs what is not read (#773); one using only an unread action is unknown.
- **Reach.** A run records the paths it is given and those its settings exclude, so a question can say what share of the
  product's lines it reaches (`questions/reach.py`). Auxiliary code and an outside generator's output
  (`SourceFile.generator`) are not counted; the project's own generator's output is.
- **Suppressions.** Rules a configuration turns off and suppression comments feed the score's strength
  (`facts/suppressions.py`).

## Questions

A question (`questions/`) answers one thing per language or format in each unit ("what coverage does CI report for
Python?"). Answers are the stable, machine-readable interface (`--answers`); checks depend on questions, never on
extractors. An answer is:

- **yes**, with the facts that show it;
- **no**;
- **unknown**, with what was not read;
- **impossible**: no known tool provides it for the language (Go's coverage tools measure no branches). This follows
  from what the tools declare, so a new language picks up every tool that already reads its files.

Tool-based questions share one shape (`ToolAnswer`, `questions/tooling.py`).

## Policy

A policy (`policy/*.py`, one per practice) maps answers to statuses; `--strict` adjusts the policy, not the questions.
Every result that does not pass carries a hint (`hints.py`, `policy/hints.toml`). Each table (`policy/*.toml`, found by
`policy_tables.py`) opens with a comment saying what it holds. The scored tables' digest is pinned beside
`SCORE_VERSION`: changing one needs a new score version.

## Checks and results

A check (`checks/`) names its question and policy (`answered_check`). `judging.py` keeps each place (one ecosystem in
one unit), so no view re-judges. A check of the repository as one, its files or its CI configuration, is a
`repository_check`; its tools, reading no language, are claimed by argv through `facts/claimed.py`.
`tests/test_architecture.py` holds every built-in check to one of the two, and lets only repository checks and listed
modules of `checks/` and `questions/` use regex.

### Ids and locations

Every view addresses a check, a place and a next step by the same stable id, built only in `addresses.py` (#550):

| What | Built by | Example |
| --- | --- | --- |
| a check | `check_id(check)` | `check-coverage` |
| a place | `place_id(check, ecosystem, unit)` | `check-coverage--cpp--root` |
| a unit's auxiliary code | `place_id(check, ecosystem, unit, auxiliary=True)` | `check-static-analysis--cpp--root--auxiliary` |
| a place of the whole project | `place_id(check, ecosystem, "")` | `check-license--project` |
| a next step | `step_id(check, ecosystem, unit)` | `step-coverage--csharp--root` |
| an unread item's next step | `unread_step_id(detail)`, a digest of its text | `step-unread-3f2a9c01d4e5` |
| a language's view | `language_id(language)` | `language-cpp` |

Each part is a `key(name)`: lower case, `+` as `p`, `#` as `sharp`, a leading `.` as `dot`, any other run of characters
but letters, digits and `_` as one `-`, so `--` only separates parts. The root unit is `root`; the whole project's gates
are `project`.

A detail (`core.Detail`) carries the `file` and `line` it is about, given by the code that writes it (`Detail.at(text,
fact.origin)`), never parsed from its text.

## Views

The views (`views/`) share their wording through `views/common.py`; "About the project" (`about/`) shows facts that are
never judged. A check puts what changes no status and no score in `Result.notes`, not its details; `notes.py` lists
them, with skipped checks and what the project could also use, at the end of every report (#686). No view tells
anything by colour alone. See [Usage](usage.md#what-you-see) and [the score](score.md).

## Adding a check

Add a module to `checks/` whose check (`answered_check`) names a question (`questions/`) and a policy (`policy/`, tables
in `policy/*.toml`), or a `repository_check` for the repository as one. Add its row to [the Checks page](checks.md),
its entry to `explanations.WHY`, fixtures that pass and fail it, and a changelog fragment.

## Adding an ecosystem

See [Adding an ecosystem](plugins.md#adding-an-ecosystem). `tests/test_ecosystem_contract.py` checks that the
well-configured fixture passes every check that applies; the ecosystem also needs a [corpus](../corpus/README.md)
project. A component lives with the only language that uses it until a second needs it, then moves to a shared module.

## Tests that keep this true

- Snapshots (`tests/snapshots`) hold each fixture's results, answers and facts exactly.
- Adding a language edits no shared list and changes no other fixture's results.
- Each reference project's report matches the one signed off; CI sweeps the whole corpus weekly for crashes.
