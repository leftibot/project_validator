# Changelog fragments

Each change adds its [CHANGELOG.md](../CHANGELOG.md) entry here as its own file (#540), so open pull requests never
conflict. A release moves them into its section ([Releasing](../CONTRIBUTING.md#releasing)).

- **File:** `changelog.d/<slug>.md`, lower case with hyphens. Fragments are added in file-name order.
- **Content:** one Markdown bullet with a bold lead, further lines indented by two spaces, wrapped at 120 columns, no
  blank line. Link issues by full URL. Anything else fails the tests.
- **When:** every pull request that changes `project_validator/`, or CI's `lint` job fails. A change with nothing to
  tell users is labelled `no-changelog` instead, before pushing (the label is read when CI starts).

Example, `unread-ci-steps.md`:

```markdown
- **Unread CI steps** ([#478](https://github.com/found-empty/emptyproof/issues/478)): `lukka/run-cmake`
  and `actions-rs/cargo` are read as the commands they run.
```
