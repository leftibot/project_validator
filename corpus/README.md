# The project corpus

Real repositories, each pinned to a commit and validated as their authors wrote them: the regression suite beside the
fixtures in `tests/fixtures`. Recordings are made when needed, never committed; only the reference projects'
signed-off reports are kept.

- `projects.toml` lists each project: `owner/repo`, the pinned commit, the ecosystems it stands for (a recording must
  detect each), notes, and the open issues about what the validator gets wrong on it.
- A recording holds, per project, the project map, the results judged with `--allow-unknown`, and what strict judging
  adds.

A wrong result found on a corpus project is an issue named in the manifest's `issues`; where a small project reproduces
it, `tests/regressions/` holds a test marked `@unittest.expectedFailure  # upstream #N` until the fix.

## Running

```sh
python -m corpus record out/head              # fetch (once), validate, write out/head/<owner>--<repo>.json
python -m corpus record out/head fmtlib/fmt   # one project
python -m corpus diff out/base out/head       # the checks whose status changed, per project (--full for diffs)
python -m corpus fetch                        # fill the cache and stop
python -m corpus record out/head --shard 2/4  # one CI shard
```

`record` exits 1 when a project crashes extraction or an ecosystem it stands for is not detected, unless the manifest
names open issues against it. Checkouts are shallow clones in `$EMPTYPROOF_CORPUS`, else
`~/.cache/emptyproof/corpus` (`--cache DIR`), about 9 GB; a manifest with `history = true` (`reference.toml`)
fetches its projects with their history and tags, as a clone has them. `--jobs N` validates N projects at once
(default 4); `--manifest FILE` reads another manifest.

CI's weekly `corpus` workflow records the whole corpus in 4 shards (also run on demand). A shard fails only when a
project falls short with no issue to account for it.

## Reference projects

`reference.toml` lists the projects whose reports must be right before the release (#552). Once a project's report is
signed off, its recording goes in `expected/`:

```sh
python -m corpus --manifest corpus/reference.toml record corpus/expected owner/repo
```

On each pull request, CI records them all with `--expected corpus/expected`: a crash, an ecosystem not detected, or
any difference from a signed-off report fails the job. To accept a difference, commit the new file from the job's
`reference-projects` artifact.

## Adding a project

Pick a repository that uses its ecosystem's usual tooling, pin its current commit (`git ls-remote
https://github.com/owner/repo HEAD`), add it to `projects.toml` (`tests/test_corpus.py` checks the manifest), run
`python -m corpus record out/new owner/repo`, and file an issue for each wrong result, listed in `issues`.

## Reviewing the results

[review/](review/README.md): one agent per project judges whether the results and advice are right.
