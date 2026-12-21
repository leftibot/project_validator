# Reviewing the corpus with agents

A [recording](../README.md) shows what the validator says about real projects; a review judges whether it is right. One
agent per project follows [PROMPT.md](PROMPT.md) and writes a `report.json` ([REPORT-FORMAT.md](REPORT-FORMAT.md)). Each
round has a `sample-YYYY-MM.txt` (its projects, one per line; `experiment` after a name means the agent also applies the
top next step) and a `results-YYYY-MM.md` (its summary and the issues filed). The latest is
[results-2026-11.md](results-2026-11.md).

## Running a review

1. **Choose the sample** across ecosystems, sizes and quality, with a few projects from earlier rounds; about one in
   five runs the experiment.
2. **Fetch**: `python -m corpus fetch NAME…`.
3. **Dispatch one agent per project** with PROMPT.md and: `PROJECT` (`owner/repo`), `CHECKOUT` (its cached checkout,
   read-only), `VALIDATOR` (this repository at the commit under review, read-only, and how to run it), `OUT`
   (`OUT/<owner>--<repo>`) and `EXPERIMENT` (`yes` or `no`). Limit each run's memory (`ulimit -v 8000000`,
   [#469](https://github.com/found-empty/emptyproof/issues/469)).
4. **Count**: `python -m corpus review OUT` prints the findings by kind, severity and check, the gaming moves, the
   experiments and the verdicts.
5. **Summarise** by cause, checking each against the reports' evidence; a cause seen in several projects outweighs one.
6. **File one issue per cause**, and add it to the projects' `issues` in [../projects.toml](../projects.toml) when the
   recording reports the shortfall (a crash or an undetected ecosystem).

The per-project reports stay out of the repository: they quote projects at length and go stale. Keep them with the round
(a CI artefact or release asset) and link them from its summary.
