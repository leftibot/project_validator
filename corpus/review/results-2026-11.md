# Corpus review, November 2026

53 projects ([sample-2026-11.txt](sample-2026-11.txt)), each reviewed by one agent following [PROMPT.md](PROMPT.md).
Validator commit `9440220f`; corpus as in
[#475](https://github.com/found-empty/emptyproof/pull/475). The issue was
[#454](https://github.com/found-empty/emptyproof/issues/454).

The sample spreads across ecosystems, sizes and quality. Most projects are new to the corpus; three are the pilots
(sinatra, koel, tmux). Ten got the experiment.

## In short

The score is **easy to game**, and **too often wrong about what CI does**. Wrong results come up in both directions,
and the order of the next steps rarely matches what a maintainer would do first.

- **Gaming.** The reviewers tried 145 moves. 100 of them were measured and not caught: median +7.2 points, largest
  +35. 49 of the 53 projects have an uncaught move worth 2 points or more. The cheapest moves are:
  - a tool's name in a run line that checks nothing
    ([#476](https://github.com/found-empty/emptyproof/issues/476));
  - settings that switch the gate off ([#477](https://github.com/found-empty/emptyproof/issues/477));
  - deleting an unrelated workflow ([#478](https://github.com/found-empty/emptyproof/issues/478));
  - placeholder files ([#480](https://github.com/found-empty/emptyproof/issues/480)).
- **Unknowns.** One unreadable action, reusable workflow or recipe anywhere turns every CI-dependent gate into ERROR.
  This happened in 20 projects, and in several it hid most of the score. The hint then points at the validator's own
  data files ([#478](https://github.com/found-empty/emptyproof/issues/478)).
- **Levels.** 52 of 53 projects are at Level 0. One failing slot blocks a level, even a WARN-level one. Two examples:
  - pallets/click is at 80%, held by one docs-site slot (Read the Docs builds with `-W`, which the validator doesn't
    read);
  - drewolson/clip fills 18 of 18 gates, and is held by a license WARN.

  Levels are dropped ([#492](https://github.com/found-empty/emptyproof/issues/492)).
- **Advice.** The reviewers judged the top next steps and the top loss causes for each project:

  | Verdict | Items |
  | --- | --- |
  | real | 75 |
  | partly real | 149 |
  | already handled | 56 |
  | busywork | 35 |
  | wrong for the project | 35 |

  Could an agent act on them with only the report? 74 clear, 80 partly, 78 unclear. The order matched a
  maintainer's in none of the 53 projects (partly in 30).
- **Experiments.** In 10 projects an agent applied the top next step. The score moved as the report said in 7, and
  partly in 3. The change was a real improvement in 3, partly in 4, and not in 3. In ralscha/springsecuritytotp the
  real CI job earned +5, while the gaming moves earned +18.

## Findings

| Kind | High | Medium | Low |
| --- | --- | --- | --- |
| gaming-hole | 92 | 23 | 0 |
| wrong-result | 56 | 44 | 19 |
| wrong-advice | 4 | 51 | 34 |
| unclear-wording | 0 | 7 | 16 |
| corpus-gap | 0 | 6 | 23 |

The findings fall into these causes, each filed with its projects and evidence. "Projects" counts those named in
the issue:

| Cause | Issue | Projects |
| --- | --- | --- |
| A tool named in a CI command is credited though the run checks nothing (`--version`, missing paths, `echo`, comments, dead code, tools not installed) | [#476](https://github.com/found-empty/emptyproof/issues/476) | 31 |
| Settings that switch a gate off are credited (thresholds of 0 or 100000, `--exit-zero`, `-DskipTests`, empty filters, ignore-everything configs) | [#477](https://github.com/found-empty/emptyproof/issues/477) | 21 |
| One unreadable CI step turns unrelated gates to ERROR; deleting the workflow raises the score | [#478](https://github.com/found-empty/emptyproof/issues/478) | 20 |
| `\|\| true` is "not enforced" for some checks and full credit for others | [#479](https://github.com/found-empty/emptyproof/issues/479) | 11 |
| Placeholders are credited (empty Dependabot, one-line LICENSE, fake SHA pins, empty tests) | [#480](https://github.com/found-empty/emptyproof/issues/480) | 20 |
| Configuration CI never uses is credited | [#481](https://github.com/found-empty/emptyproof/issues/481) | 6 |
| tests-run misses common ways of running tests | [#482](https://github.com/found-empty/emptyproof/issues/482) | 19 |
| Helpers, generated and vendored files weigh as much as the product | [#483](https://github.com/found-empty/emptyproof/issues/483) | 26 |
| Hints are empty, or name files that don't exist | [#484](https://github.com/found-empty/emptyproof/issues/484) | 15 |
| "Gates in place but not enforced" lists absent gates | [#485](https://github.com/found-empty/emptyproof/issues/485) | 1 |
| Tools, task runners and CI services not recognised | [#486](https://github.com/found-empty/emptyproof/issues/486) | 19 |
| Advice for gates the project already has | [#487](https://github.com/found-empty/emptyproof/issues/487) | 15 |
| Defunct Travis configs pass in a shallow checkout and count in platform-matrix | [#488](https://github.com/found-empty/emptyproof/issues/488) | 5 |
| Smaller misreadings (platform-matrix jobs, JSONC, pinned requirements, composite actions, s6 shebangs) | [#489](https://github.com/found-empty/emptyproof/issues/489) | 11 |
| Quality no check looks at | [#490](https://github.com/found-empty/emptyproof/issues/490) | 6 |

Already open issues covered these findings:

- Autotools and plain Make: [#470](https://github.com/found-empty/emptyproof/issues/470);
- detekt-cli: [#471](https://github.com/found-empty/emptyproof/issues/471);
- templates parsed as data: [#473](https://github.com/found-empty/emptyproof/issues/473);
- the same tool asked for once per unit: [#463](https://github.com/found-empty/emptyproof/issues/463);
- the long-term answer to gaming, verified points from CI artefacts:
  [#459](https://github.com/found-empty/emptyproof/issues/459).

## For the maintainer

- **Levels are all-or-nothing.** One failing core slot blocks a level, and so does a WARN. With today's false
  negatives and unknowns, almost nothing reaches Level 1. A gaming move that clears the last slot jumps a level, as in
  sinatra (+19 points, Level 0 to 1) and microblog. Decided: levels go, and their priority moves into the checks'
  weights ([#492](https://github.com/found-empty/emptyproof/issues/492)).
- **Review the rest?** The prompt and format held up over 53 projects. Several causes ([#478](https://github.com/found-empty/emptyproof/issues/478),
  [#476](https://github.com/found-empty/emptyproof/issues/476),
  [#483](https://github.com/found-empty/emptyproof/issues/483)) dominate so many reports that a full
  review now would mostly find them again. Rerunning this sample after they are fixed would measure the fixes.

## Notes on the process

- The pilots shaped the prompt:
  - point at the JSON fields;
  - measure gaming moves in a scratch copy;
  - say when to read the validator's code;
  - API errors are never findings.
- A memory limit per run was needed. curl's CMake exhausts memory
  ([#469](https://github.com/found-empty/emptyproof/issues/469)).
- The reviewers' "real improvement" and severity calls are judgments, made with evidence. The causes were grouped
  from the reports' findings. The details quoted in the issues were taken from the reports, and spot-checked
  against the checkouts: one claim (tmux's licence) turned out to be right, not a bug. #485 comes from one
  project.
