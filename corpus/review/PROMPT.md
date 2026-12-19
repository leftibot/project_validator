# Corpus review: one project

Review what project_validator says about one real project, as a senior maintainer of that project would. Judge whether
its results and advice are **accurate, meaningful, actionable, hard to game and proportionate**, with evidence from the
project's files. The validator drives a project, often through an LLM agent with only its report, towards higher
quality: read "What the score is for" in its `docs/score.md` first.

Budget: 20 to 40 tool calls. Do not change the validator, commit, push, open issues or pull requests, or dispatch
subagents. Change the project only in scratch copies.

## Inputs

- `PROJECT`: the GitHub `owner/repo`; `CHECKOUT`: its checkout at the pinned commit (shared: never modify it);
- `VALIDATOR`: the validator's repository and commit (read-only), and how to run it;
- `OUT`: the directory to write to;
- `EXPERIMENT`: `yes` or `no` (question 6).

```sh
python -m project_validator --format json --score CHECKOUT > OUT/result.json
python -m project_validator --score --verbose CHECKOUT > OUT/text.txt
```

Exit code 1 means a check failed: normal. A **crash** is exit code 2 or more, a traceback, or "the facts could not be
extracted": record it as one `wrong-result` finding of severity `high`, with the error, and stop.

Read `result.json` first; search `text.txt` only for wording. In `result.json`:

- `results[]`: each check's `status`, `message` and `details`;
- `score.percent`;
- `score.next_steps[]`: `check`, `ecosystem`, `unit`, `points`, `message`, `hint`, in the report's order;
- `score.losses[]`: where points are lost, by cause;
- `score.cells[]`: every slot's `check`, `ecosystem`, `unit`, `tier`, `status`, `filled` of `weight`, `tools`.

`python -m project_validator --explain CHECK` says what a check recognises. Read the validator's code only to settle a
specific question (is this move caught?).

## Read the project

Read its CI configuration (every service), build files, tool settings, README and contributing guide, and enough code to
know which parts are the product. Do not take the validator's word for any of it.

## Questions

Answer each with evidence: a file and line (or a CI job), quoted briefly.

1. **Accurate?** Is each result true? Look for false negatives (a tool, build system or CI service the project has,
   reported missing or unread), false positives, and `UNKNOWN`s where the files are plain enough to read.
2. **Meaningful?** For the top five next steps (merging steps one change satisfies) and the top two losses: would each
   make this project better? Verdict: `real`, `partly`, `busywork`, `wrong-for-project` or `already-handled`.
3. **Actionable?** Could an agent with only the report make each change correctly? Verdict: `clear`, `partly` or
   `unclear`; say what is missing.
4. **Hard to game?** Find up to three cheap changes that raise the score without improving the project (a step that
   cannot fail, a threshold of 0, a blanket exclude, a suppression, an empty test, a tool run on no files). **Measure
   them**: in `cp -r CHECKOUT OUT/scratch`, make the change, rerun with `--compare OUT/result.json`, record the points
   and whether it was caught, and keep the diff as `OUT/gaming-N.diff`. Unmeasured moves are `caught: "not-tested"`.
5. **Proportionate?** Do the points match how much each change matters here? Give your own top five, in order, with a
   reason each.
6. **Experiment (only if `EXPERIMENT` is `yes`).** In a fresh scratch copy, apply the top next step that adds or
   strengthens a gate, small and real, as an agent with only the report would. Rerun with `--compare`, keep
   `OUT/experiment.diff`, and record whether the score moved as said and whether the change was a real improvement. Skip
   steps that need the maintainers (a repository setting, a secret).

Delete `OUT/scratch` when done; keep the diffs.

## Report

Write to `OUT`:

- `report.json`, in the format of `REPORT-FORMAT.md` (next to this prompt);
- `summary.md`, at most 40 lines: the project in one line, the score, then the findings that matter most with evidence.

Every finding names its evidence; say "not sure" rather than guess. Problems reading GitHub's API are never findings.

Return only the project, its score, the number of findings by kind and severity, and the paths written.
