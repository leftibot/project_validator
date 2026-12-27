# Project reports

Reports on the reference projects, scored nightly by the latest validator ([the
score](../docs/score.md)) and published on the [project
site](https://found-empty.github.io/emptyproof/project-reports/)
([#295](https://github.com/found-empty/emptyproof/issues/295),
[#455](https://github.com/found-empty/emptyproof/issues/455)):

- a page per project: where it loses points, its next steps, its history, every gate and its full HTML report;
- an index, sortable by any column and filtered by language, kind and size (the product's lines: small under 10,000,
  medium under 100,000, large above);
- a badge per project;
- `data/latest.json`, every project's numbers ([schema](../project_validator/schemas/project-reports.schema.json)).

They are not a competition: the index has no rank, and each change shown is the project's own since its last report.

## Badge

Each project's page shows its badge's Markdown, `![project_validator score](https://img.shields.io/endpoint?url=...)`,
with the endpoint

```text
https://found-empty.github.io/emptyproof/project-reports/badges/OWNER--REPO.json
```

## Adding your project's report

For the first release the reports are the reference projects alone
([`corpus/reference.toml`](../corpus/reference.toml), [#552](https://github.com/found-empty/emptyproof/issues/552)),
and a test keeps the two lists the same: an entry joins both. A reference project needs no OSI-approved licence.

Open a pull request that adds an entry to [`projects.toml`](projects.toml):

```toml
[[project]]
name = "owner/repo"            # on GitHub
language = "Rust"              # an ecosystem label of the support matrix
kind = "library"               # library, application or tool
consent = "https://github.com/owner/repo/issues/123"   # the maintainers' approval
# optional:
# branch = "main"              # else the default branch
# auxiliary = ["scripts/"]     # as --auxiliary takes them
# exclude = ["testdata"]       # as --exclude takes them
# license = "MIT"              # when GitHub can not tell which it is
```

`consent` links to a maintainer's approval, or the pull request is by a maintainer and links to itself. (The seed
entries, `consent = "seed"`, were listed without asking; a new entry can't be one.)

The `project-reports-check` workflow checks each added or changed entry (a public, unarchived repository with an
OSI-approved licence, at most 2 GB, a known language and kind, consent, not already listed) and scores it;
`project-reports-comment` posts the preview on the pull request.

## Removing your project's report

Maintainers can remove their project at any time: [open a removal
request](https://github.com/found-empty/emptyproof/issues/new?template=project-report-removal.yml), or a
pull request deleting the entry. Its pages, badge and history leave the site with the next run.

## Every night

The `project-reports` workflow runs at 03:17 UTC. Monday to Saturday it scores only projects with a new commit, no
result, or a result of an earlier score version; on Sundays and on demand, every project.

1. **Score**: one job per project shallow-clones it and scores it with `--allow-unknown`, counting the checks that
   needed it. These jobs have a read-only token and no secrets: the validator only parses files.
2. **Record**: the only job that can write adds the night to the `project-reports-data` branch (`latest/`, `previous/`,
   `reports/`, and one `history/` line per project per night). The branch is one commit, replaced nightly.
3. **Publish**: the `pages` workflow builds and deploys the site.

A score that changes without a new commit was changed by the validator, and the page says so. A crash, or a check judged
only with `--allow-unknown`, is a validator bug to file.

## Running it locally

```sh
python -m project_reports matrix --changed out/data             # the projects with something new since out/data
python -m project_reports evaluate out/results                  # every project (and its HTML report); or: ... uber/h3
python -m project_reports record out/results out/data --date 2026-11-18
python tests/build_site.py out/site --project-reports out/data  # the site, project reports included
python -m project_reports check --base old-projects.toml --out preview.md
```
