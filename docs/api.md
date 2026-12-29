# The library API

`emptyproof.api` is emptyproof as a library, for the other Found Empty tools
([#975](https://github.com/found-empty/emptyproof/issues/975)). Everything outside this module is internal.

```python
from emptyproof import api

analysis = api.analyse("path/to/project", exclude=["build"])
for check in api.results(analysis).checks:
    print(check.check, check.status, check.message)
score = api.score(analysis)
print(api.render(analysis, "markdown", scored=True))
```

## Stability

- **Provisional before 1.0.** A minor release may change the API. When it changes a JSON form, it bumps that form's
  version (`Results.version`, `Score.version`), as the CLI's JSON output does. Semantic versioning starts at 1.0.
- **The score version is separate:** results can score differently in any release, and `Score.version` says so.
- **Not in the API:** `--facts`, `--map`, `--answers` and the TUI work on the internal models, and can change at any
  time.

## Functions

- **`analyse(path, **options) -> Analysis`:** the whole extraction and every check, once. It takes the CLI's options:
  `exclude`, `auxiliary`, `primary`, `only`, `skip`, `plugin_dirs`, `allow_unknown`, `allow_official_tags`,
  `max_file_size`, `local_checks`, `fetch`, `scored`, and `progress`, which is sent each stage and check as it starts
  and ends. It reads the project's `.emptyproof.toml` as the CLI does.
- **`results(analysis) -> Results`:** each check's result and its places. `Results.as_dict()` is `--format json`
  without the score.
- **`score(analysis) -> Score | None`:** the percent, whether every check was judged, and the summary line.
  `Score.as_dict()` is the JSON score section. It's None when the analysis wasn't scored or extraction failed.
- **`render(analysis, format, *, scored=False) -> str`:** the report as `--format text|markdown|json|html` prints it,
  without colour; `scored=True` adds the score, as `--score` does.

Nothing extracts again after `analyse`: the other functions read the same analysis.

## Errors

- **`UsageError`** (a `ValueError`): an option `analyse` can't use. An unknown check, a plugin that won't load, a
  refused `.emptyproof.toml`, a path that isn't a directory, or a missing dependency.
- **`ExtractionError`** is never raised: `Analysis.error` holds it, every check is UNKNOWN and there's no score, as in
  the CLI's report.

## Network and threads

- **The network** is used only with `fetch=True`, to fetch the workflows and actions CI names from other repositories.
- **Not thread-safe:** caches and the condition registry are shared across a process, so run one analysis at a time.

## Views

Views of what emptyproof read (silences, code roles, CI compilers, warning settings, warnings as errors) are added
one at a time: [#974](https://github.com/found-empty/emptyproof/issues/974),
[#989](https://github.com/found-empty/emptyproof/issues/989),
[#990](https://github.com/found-empty/emptyproof/issues/990),
[#991](https://github.com/found-empty/emptyproof/issues/991) and
[#992](https://github.com/found-empty/emptyproof/issues/992).
