# The tooling score

The console and HTML reports always show the score; `--score` adds it to the other outputs. It never changes the
statuses or the exit code by itself. This is score **version 69** (`SCORE_VERSION` in `project_validator/score.py`).

> **87% · 41 of 47 gates in place**

## What the score is for

The score counts the quality gates that keep code from getting worse, so the way to raise it is to put gates in place
and keep them on. It must be hard to game: a gate that cannot fail, a rule turned off or a tool that reaches no code
earns less than the real gate. It measures whether the gates are in place, not the code itself.

## The formula

A **slot** is one check's result for one language in one unit (a `place` in `--format json`); a check of the whole
project (licence, CI) is one slot, and a check that does not apply is no slot. The score is the weighted share of the
slots filled:

```text
score  = sum(weight × fill) / sum(weight)                        100% only when every slot is filled
fill   = mean over the slot's lines of worth(line) × strength    the strongest tool's strength
worth  = product of the values of the line's causes              each cause's value in policy/causes.toml
weight = tier × max(floor, size) × max(floor, unit size) × priority
```

- **Lines and causes:** each result splits its lines by cause (passing, warning and why, absent, not known; see
  [rules.md](rules.md)). A failure fills the lines its gates reach; an unknown fills what the runs read earn, so
  deleting an unreadable workflow never raises the score.
- **Size:** a language's share of its unit's product lines, and the unit's share of the project's. Test, tooling,
  example and vendored code count for no language's size. Project slots take neither. Languages folded into one slot
  (the formats of a data slot) weigh the same way, each at least the floor.
- **Tier:** core 1, auxiliary code 0.5 (never more than its language would weigh as the product), project 1.
  Auxiliary code is asked only the checks `[tiers.auxiliary]` lists.
- **Priority:** the check's group (finds defects, hardens, no defects); every check in no group weighs 1.
- **Scored as `full` or `penalty`**, each check once (`[scored]`). A `penalty` check finds defects itself and only
  takes points away: passing, it is no slot; finding defects, its slot fills the share of its items without one (files,
  or CI configurations). The README's badges are shown in "About the project", not scored.

The numbers are in `project_validator/policy/score.toml` (`[tiers]`, `[weights]`, `[priority]`, `[scored]`), and
each cause's status and value in `project_validator/policy/causes.toml`, each with its reason. A change to them bumps
the score version.

## Strength

A tool's **strength** is 1 less the weights of what its configuration turns off and of the suppression comments in the
code. A slot is filled as far as its strongest tool is strong; below half strength a passing gate warns, turned down,
and is a next step.

- Turning everything off (clang-tidy's `-*`, `-w`) everywhere counts the tool as not run. A diagnostic that finds bugs
  weighs most, less with a comment saying why, least for some paths only; a rule that finds no bugs (naming, line
  length) or formatting weighs nothing. "For some paths" is ruff's and flake8's `per-file-ignores`, an ESLint
  `overrides` entry or flat-config object with `files`, a `.clang-tidy` in a subfolder.
- An allowed suppression comment in the code, tests and tooling too (`NOLINT`, `# noqa`, `eslint-disable`, ...: one
  naming its rule and giving a reason, [rules.md](rules.md#7-suppressions)) that turns off a bug-finding rule weighs
  by its density per thousand lines of the tool's languages (all but test data), less than turning the rule off. One
  that breaches costs no strength: its file's lines fill nothing instead.
- A rule `policy/test_idioms.toml` lists as wrong for test code (ruff's `S101` for pytest's `assert`, clippy's
  `unwrap_used`) weighs nothing turned off only for test files. Turned off for product code, it counts.
- A comment naming a glob that covers a check (`# cppcoreguidelines-pro-bounds-*: parsers index by design`) is the
  reason for each check it covers.

The weights are in `policy/strength.toml`; which diagnostics find bugs in `policy/diagnostics.toml` (every rule of a
tool it does not name does).

## Extra credit

In the checks `[extra_credit]` lists, a second distinct tool in a slot earns a quarter of a slot more, a third a tenth;
tools of one family (ruff and flake8) count once. Extra credit is held until every slot is filled, so above 100% always
means every gate is in place.

## Where points are lost

Every report splits what the score lacks of 100% by cause, with what corrects each: gates that fail, answers not known,
each kind of warning (the core without the rest, line coverage where branches can be measured, a weaker run, an
incomplete property, a run only after merge or on labelled pull requests, other), tools that reach only part of the
code, tools weakened by what is turned off, and defects the validator found.

## Next steps

Every unfilled slot is a next step with the points it is worth, most first, its hint fitted to the project's own files
and tools (`policy/hints.toml`): `coverage (C++ in lib): +4.2 points; consider measuring branch coverage in CI: gcovr
--xml, llvm-cov report`.

A slot whose answer is unknown is no step of its own: each item not read is one, naming its file and step, worth its
share of every slot it hides (a slot's points split evenly over its unread items). Its action is `--fetch` for another
repository's workflow or action, else running the tool in a step the validator reads.

## Gates

A slot is **in place** when it passes (#935); one that does not apply is no slot. The summary counts the slots in
place; `--strict` fails the run (exit 1) unless every check is in place everywhere; `--require CHECK[,CHECK...]`
(exit 3, the reason on stderr) unless those checks are, by status, so a check the score leaves out counts too;
`--min-completeness PERCENT` (exit 3) unless the score, without extra credit, is at least that. Exit 3 wins over a
failing check's 1, so a CI gate on a floor tells the two apart. A slot whose strongest tool is below half strength
warns, turned down (#931), so it is not in place. A required check that applies nowhere is met; one `--only` or
`--skip` leaves out is a usage error. `--require-tier core` decides each of these by product code alone: auxiliary
code is still shown and scored, but leaves the exit as it is (#934). `--only`, `--skip` and `--require-tier`
are recorded with the score, like the lists of [Code named apart](rules.md#3-product-auxiliary-test-data):
`--compare` refuses runs that judged other checks or tiers.

## Since an earlier score

`--compare BEFORE.json` says what changed since an earlier `--format json --score` run, slot by slot:

```text
Since before.json: 87% → 84% (-3 points)
Regressions:
  - sanitizers (C++): pass → fail, -4.6 points; no longer runs ASan
Gains:
  - static-analysis (C++): warn → pass, +1.6 points; now runs cppcheck
```

A slot regresses when it fills less, is no longer known, no longer runs a tool it ran, or is new and not filled.
`--no-regression` fails the run on any regression. Scores of different versions are not compared.

## JSON

With `--format json --score`, `score` sits beside `results`: the percent, every slot (`cells`) with its weight, fill and
strength, the `next_steps` and the `losses`; with `--compare`, `compared` holds the regressions and gains. The schema is
`project_validator/schemas/results.schema.json`.
