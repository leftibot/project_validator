# Fixing findings

1. **Start from the next steps.** Every report lists them, worth the most first; **where points are lost** says the same
   by cause ([the score](score.md)).
2. **Read what the check asks.** Each check's name links to [the Checks page](checks.md) (`emptyproof --explain
   CHECK` prints the same), and each language to its [ecosystem page](ecosystems/): the tools and settings that count.
3. **Find where it was found.** A result's details name files and lines. The HTML report's facts browser traces each
   answer to the CI job, command or setting it came from.
4. **Put the gate in CI**, where it can fail the build ([what counts](checks.md#what-counts-for-every-ecosystem)). Rerun
   with `--compare BEFORE.json` to see what moved.

## When the report is wrong about the project

- **Code that is not the product** (scripts, examples, docs): name it with `--auxiliary`, or the product with
  `--primary`. Its failures become warnings.
- **An unknown answer** (`ERROR`): something that decides it could not be read, such as a matrix computed by an
  expression or a reusable workflow in another repository. `--allow-unknown` judges by what could be read; an issue
  lets the gap be fixed.
- **A tool the validator does not know**: a [plugin](plugins.md) can teach it, and an issue can add it for everyone.
