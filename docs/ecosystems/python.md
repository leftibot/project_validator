# Python

Learn more: [Python](https://www.python.org/).

Recognised by `.py` sources, `pyproject.toml` or `setup.py`. Tools count run directly, as `python -m`, through uv,
Poetry, Pipenv, PDM, Hatch or pipx, and in the tox environments, nox sessions and hatch scripts CI runs. A nox
`session.run` behind an `if` on the environment (`os.environ.get("CI")`) counts only where CI's environment meets it;
unknown where it does not settle it.

## `tests-run`

`test_*.py` or `*_test.py` files (`*_tests.py` under a tests directory), or any module with `unittest.TestCase` classes,
run by pytest, unittest (`coverage run -m` too), nox, or as a script (`python tests.py`). A `pyproject.toml` whose
packages all live outside its directory (Poetry `packages` with `from`, Polylith bricks) is skipped. Stubs (`.pyi`)
are tested by mypy's stubtest (`python -m mypy.stubtest`).

## `fuzz-testing`

atheris targets (files calling `atheris.Setup` or `atheris.Fuzz`), run by `python <target>.py`. Property-based:
Hypothesis. A committed corpus directory the run is given (`python <target>.py corpus/`) or one restored by
`actions/cache` is a kept corpus; without one, WARN.

## `coverage`

coverage.py (`coverage run --branch`, or `branch = true` in `.coveragerc`, setup.cfg, tox.ini or pyproject.toml) or
pytest-cov (`--cov --cov-branch`, also from pytest's `addopts`).
Thresholds: `--fail-under` (`--cov-fail-under`) or `fail_under`. The covdefaults plugin (`plugins = covdefaults`)
turns on branch coverage and sets `fail_under` to 100 unless the configuration sets it. Stubs (`.pyi`) are skipped,
named.

## `platform-matrix`

The toolchains are Python versions.

## `compiler-warnings`

The core is a CI test run (pytest, unittest or nox) keeping Python's default warnings; the rest is dev mode (`-X dev`
or `PYTHONDEVMODE=1`, which pytest-xdist's workers inherit too). Each counts in the units its run reaches. A filter for
all warnings lowers the defaults: `-W ignore` or `PYTHONWARNINGS=ignore` on the run, or `-p no:warnings`,
`--disable-warnings` or a bare `ignore` in `filterwarnings` in the pytest settings above it. The settings file is then
named. A later filter for all warnings overrides an earlier one (`-W ignore -W default`); one category ignored (`-W
ignore::DeprecationWarning`) lowers nothing ([#872](https://github.com/found-empty/emptyproof/issues/872)).

## `warnings-as-errors`

All warnings made errors, as the last filter for all warnings: `-W error` (or `-Werror`, pytest's `--pythonwarnings
error` and `addopts`), `PYTHONWARNINGS=error`, or a bare `error` in pytest's `filterwarnings`. One category made errors
(`-W error::DeprecationWarning`, `filterwarnings = ["error::DeprecationWarning"]`) is the core alone: it warns. Each
counts in the CI test runs it reaches; code no run reaches with them is missed.

## `type-checking`

mypy (or dmypy), pyright, basedpyright, pyrefly or ty. Strict mode: mypy's `strict = true` or `--strict`, or pyright's
`typeCheckingMode` `strict` (basedpyright's `all`).

## `mutation-testing`

mutmut (`mutmut run`; `[tool.mutmut]` or setup.cfg's `[mutmut]`), cosmic-ray (`cosmic-ray exec`) or mutatest. Changes
only: `mutmut run` given mutant names (`mutmut run 'pkg.module.*'`).

A run counts only when something fails CI on surviving mutants. mutmut 2 fails on them (unless `--CI`) where the
project pins it below 3. mutmut 3 always exits 0, so its job must check the results: a command reading `mutmut results`
(`test -z "$(mutmut results)"`) or `mutmut-cicd-stats.json`. cosmic-ray needs `cr-rate --fail-over` below 100 in its
job; mutatest needs `--exception` (`-x`).

## `code-formatting`

`ruff format --check` (or `--diff`; `[tool.ruff]`, ruff.toml or .ruff.toml), `black --check` (`[tool.black]`; `--diff`
alone exits 0), `autopep8 --exit-code` or `yapf --diff`; the `psf/black` or `astral-sh/ruff-action` actions; the
`ruff-format` or `black` hooks.

## `function-limits`

lizard.

## `static-analysis`

`ruff check`, pylint or flake8 (also `py-actions/flake8`).

## `copy-paste-detection`

PMD CPD (`pmd cpd`) or jscpd with a `threshold`.

## `security-scanning`

bandit, or `ruff check` with its `S` rules selected; semgrep failing on findings (CodeQL warns).

## `dependency-management`

Dependencies in `pyproject.toml`, `setup.py` or requirements files are locked by a committed `uv.lock`, `poetry.lock`,
`pdm.lock`, `Pipfile.lock` or `pylock.toml`, or by requirements pinned with `--hash`. Requirements files in `.github`,
and those of docs and tooling, are not the product's. A conda `environment.yml` needs its own lock: conda-lock's
`conda-lock.yml` or explicit `conda-<platform>.lock` specs.

## `dependency-audit`

pip-audit (or `pypa/gh-action-pip-audit`) or `safety scan`.

## `license`

`[project] license` in `pyproject.toml`.

## `committed-artifacts`

`__pycache__/`, `*.py[co]`, `*.egg-info/`, a top-level `dist/` or `build/`.

## `vcs-ignore`

`__pycache__/` or `*.py[cod]`.
