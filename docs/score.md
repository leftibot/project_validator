# The tooling score

The console and HTML reports always show the score; `--score` adds it to the other outputs. It never changes the
statuses or the exit code by itself. This is score **version 15**.

> **87% · 41 of 47 gates in place**

## What the score is for

The score counts the quality gates that keep code from getting worse, so the way to raise it is to put gates in place
and keep them on. It must be hard to game: a gate that cannot fail, a rule turned off or a tool that reaches no code
earns less than the real gate. It measures whether the gates are in place, not the code itself.

## 100% means every gate is in place

A **slot** is one check's result for one language in one unit (a `place` in `--format json`); a check of the whole
project (licence, CI) is one slot. The score is the weighted share of slots filled:

| Status | Fills |
| --- | --- |
| pass | the slot |
| warn (in place, short of the bar) | half of the lines it warns on; lines gated before merge fill whole |
| fail | nothing |
| skip | no slot |
| pass, by tools that reach part of the code | that share of the slot ([what counts](checks.md#what-counts-for-every-ecosystem)) |
| unknown | what the runs that were read earn, so deleting an unreadable workflow never raises the score |

Weights (`project_validator/policy/score.toml`):

- **Priority**: see [below](#priority).
- **Size**: a language's slots weigh its share of its unit's product lines, and a unit's slots its share of the
  project's, each at least 10%. Test, tooling, example and vendored code count for no language's size.
- **Auxiliary code** weighs half, never more than its language would as the product, and is not asked for the product's
  own gates: `coverage`, `fuzz-testing`, `mutation-testing`, `sanitizers`, `hardening`, `platform-matrix`,
  `ci-build-types`, `security-scanning`, `migration-safety`, `dependency-management`, `dependency-audit` and
  `dependency-updates`.
- **Not scored**: `status-badges`.
- **Defects the validator finds itself** (`data-wellformed`, `repository-hygiene`, `committed-artifacts`, `large-files`,
  `ci-current`) only take points away: passing, they are no slot.

## Priority

A check's priority multiplies its slots' weight. Every check in no group weighs 1.

| Group | Weight | Checks |
| --- | --- | --- |
| finds defects | 2 | `ci-present`, `tests-run`, `static-analysis`, `compiler-warnings`, `warnings-as-errors`, `coverage` |
| hardens | 1.5 | `type-checking`, `sanitizers`, `fuzz-testing`, `mutation-testing`, `dependency-audit`, `security-scanning` |
| no defects | 0.5 | `code-formatting`, `vcs-ignore`, `license` |

## Strength

A tool's **strength** is 1 less the weights of what its configuration turns off and of the suppression comments in the
code. A slot is filled as far as its strongest tool is strong; a gate is in place (not a next step) only when that
tool is at least half strong.

| Turned off in the configuration | Everywhere | In one file |
| --- | --- | --- |
| Everything (clang-tidy's `-*`, `-w`) | the tool counts as not run | 0.5 |
| A diagnostic that finds bugs (`bugprone-*`, `-Wconversion`), no reason given | 0.25 | 0.05 |
| The same, with a comment saying why on its line or the line above | 0.12 | 0.02 |
| A lint rule that finds no bugs (naming, line length) or formatting | 0 | 0 |

"In one file" is a setting for some paths: ruff's and flake8's `per-file-ignores`, an ESLint `overrides` entry or
flat-config object with `files`, a `.clang-tidy` in a subfolder. "Everywhere" includes ESLint's top-level `rules` and
a flat-config object without `files`.

A suppression comment in the product's code (`NOLINT`, `# noqa`, `eslint-disable`, ...) that turns off a bug-finding
rule, or names none, weighs 0.02 per thousand lines of the tool's languages (0.005 with a reason after it). Comments
weigh at most 0.5 together, and at most 0.8 of turning the same rule off. Which diagnostics find bugs is in
`policy/diagnostics.toml` (every rule of a tool it does not name does); the weights in `policy/strength.toml`.

A rule `policy/test_idioms.toml` lists as wrong for test code (ruff's `S101` for pytest's `assert`, clippy's
`unwrap_used`) weighs nothing when turned off only for test files: in a per-file entry whose paths are all tests
(`"tests/*" = ["S101"]`), or a comment in a test file. It needs no reason there. Turned off for product code, it counts.

clang-tidy's checks against undefined behaviour (`cppcoreguidelines-pro-bounds-*`, `pro-type-reinterpret-cast`,
`pro-type-union-access`, `hicpp-no-array-decay`, `hicpp-signed-bitwise`) find bugs. A comment naming a glob that covers
a check (`# cppcoreguidelines-pro-bounds-*: parsers index by design`) is the reason for each check it covers.

## Extra credit

In `static-analysis`, `security-scanning`, `dependency-audit`, `fuzz-testing`, `sanitizers`, `type-checking` and
`compiler-warnings`, a second distinct tool in a slot earns a quarter of a slot more, a third a tenth. Tools of one
family (ruff and flake8) count once. Extra credit is held until every slot is filled, so above 100% always means every
gate is in place.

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
failing check's 1, so a CI gate on a floor tells the two apart. Until a turned-down tool is a warning (#931), a slot
whose strongest tool is below half strength is not in place either. A required check that applies nowhere is met; one
`--only` or `--skip` leaves out is a usage error. `--require-tier core` decides each of these by product code alone:
auxiliary code is still shown and scored, but leaves the exit as it is (#934). `--only`, `--skip` and `--require-tier`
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
