# Jupyter

Learn more: [Jupyter](https://jupyter.org/).

A format, recognised by `.ipynb` notebooks. In a Python project, both ecosystems apply.

## `data-wellformed`

Every notebook is JSON with an integer `nbformat` and a list of `cells`.

## `tests-run`

The notebooks run: `pytest --nbmake` (or `--nbval`, `--nbval-lax`), `jupyter nbconvert --execute`, `jupyter execute`, or
papermill.

## `code-formatting`

`ruff format --check`, `nbqa black --check` or `nbqa ruff format --check`; ruff's `ruff-format` pre-commit hook from
ruff-pre-commit v0.6.0, the first whose hooks read notebooks.

## `static-analysis`

`ruff check`, or nbQA running ruff, flake8, pylint or mypy; ruff's `ruff` and `ruff-check` pre-commit hooks from
ruff-pre-commit v0.6.0. A commit `rev:` counts as current unless its `# frozen:` tag is older. A hook's own `types`,
`types_or` or `exclude_types` decide when set: `types_or: [python, pyi, jupyter]` reads notebooks at any version,
`types_or: [python, pyi]` none.

## `vcs-ignore`

`.ipynb_checkpoints/`.

## `committed-artifacts`

`.ipynb_checkpoints/`.

## Not judged

Committed outputs (nbstripout; #56).
