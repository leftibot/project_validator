"""Jupyter notebooks (`.ipynb`), judged as a format.

A notebook must parse as JSON with `nbformat` and `cells`. CI should run notebooks as tests, format and lint them,
and `.ipynb_checkpoints/` stays ignored. A Python project with notebooks uses both ecosystems.
"""

from __future__ import annotations

import json
import re

from project_validator.ecosystems.model import Ecosystem
from project_validator.ecosystems.python import RUFF_FORMATS
from project_validator.ecosystems.python.analysis import ruff_check, ruff_fixes
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, program, starts_with
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.manifests import load_json
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by, either
from project_validator.facts.wellformed import ParseError, Parser, decoded

JUPYTER = "Jupyter"
JUPYTER_ONLY = frozenset({JUPYTER})


def _joined(pieces: list[object]) -> str:
    """A cell's source given as a list: its pieces end in their newlines."""
    return "".join(map(str, pieces))  # pragma: no mutate (any separator without a newline keeps the lines)


def code_cell_lines(data: bytes) -> int:
    """The lines of a notebook's code cells: its outputs are no code (the failsafe, docs/rules.md section 3); 0 when
    it is no notebook."""
    try:
        notebook = load_json(decoded(data))
    except (json.JSONDecodeError, ParseError):
        return 0
    cells = notebook.get("cells") if isinstance(notebook, dict) else None
    sources = (
        cell.get("source")
        for cell in (cells if isinstance(cells, list) else ())
        if isinstance(cell, dict) and cell.get("cell_type") == "code"
    )
    texts = (_joined(source) if isinstance(source, list) else source for source in sources)
    return sum(len(text.splitlines()) for text in texts if isinstance(text, str))


JUPYTER_ECOSYSTEM = Ecosystem(
    label="Jupyter",
    code_lines=code_cell_lines,
    links={"Jupyter": "https://jupyter.org/"},
    kind="format",
    languages=JUPYTER_ONLY,
    source_suffixes={".ipynb": JUPYTER},
    ci_programs=(("jupyter",), ("papermill",), ("nbqa",), ("nbstripout",), ("nbconvert",)),
)


# --- Well-formedness: JSON with the notebook's keys -------------------------------------------------------------------


def _parse_notebook(_path: str, data: bytes) -> None:
    """A notebook is a JSON object with an integer `nbformat` and a list of `cells`."""
    try:
        notebook = load_json(decoded(data))
    except json.JSONDecodeError as error:
        raise ParseError(error.msg, error.lineno, error.colno) from error
    if not isinstance(notebook, dict):
        raise ParseError("not a notebook: the document is not an object")
    if not isinstance(notebook.get("nbformat"), int):
        raise ParseError("not a notebook: no nbformat version")
    if not isinstance(notebook.get("cells"), list):
        raise ParseError("not a notebook: no cells")


NOTEBOOK_PARSER = Parser(format=JUPYTER, parse=_parse_notebook)


# --- The notebooks run as tests -------------------------------------------------------------------------------------

NOTEBOOKS = TestFiles(name="notebooks (*.ipynb)", languages=JUPYTER_ONLY, path=re.compile(r"\.ipynb$"))


def _runs_notebooks(command: Command, _facts: Facts) -> Run | None:
    """pytest with the nbmake or nbval plugin, `jupyter nbconvert --execute` or `jupyter execute`, or papermill."""
    argv = resolved(command)
    if program(argv) in ("pytest", "py.test"):
        return tested() if has_option(argv, "--nbmake", "--nbval", "--nbval-lax") else None
    if starts_with(argv, ("jupyter", "nbconvert")) is not None:
        return tested() if has_option(argv, "--execute") else None
    return tested() if starts_with(argv, ("jupyter", "execute"), ("papermill",)) is not None else None


NOTEBOOK_RUNS = test_runner(
    name="notebook execution",
    languages=JUPYTER_ONLY,
    how="pytest --nbmake notebooks (or --nbval, jupyter nbconvert --execute, papermill)",
    runs=_runs_notebooks,
    tests=tests_of(NOTEBOOKS.name),
)


# --- Formatting and linting: ruff reads notebooks (its pre-commit hooks from v0.6.0, #908); nbQA runs the other tools
# on their cells ------------------------------------------------------------------------------------------------------

RUFF_FORMAT = format_tool(
    name="ruff format",
    languages=JUPYTER_ONLY,
    can={Enforcement.CHECK: "ruff format --check notebooks", Enforcement.APPLY: "ruff format notebooks"},
    formats=either(RUFF_FORMATS, flagged(("nbqa", "ruff", "format"), checks=("--check", "--diff"))),
    style=defined_by(settings=("ruff",)),
    reads=("ruff",),
)
NBQA_BLACK = format_tool(
    name="nbqa black",
    languages=JUPYTER_ONLY,
    can={Enforcement.CHECK: "nbqa black --check notebooks", Enforcement.APPLY: "nbqa black notebooks"},
    formats=flagged(("nbqa", "black"), checks=("--check",), reports=("--diff",)),
    style=defined_by(settings=("black",)),
)

_NBQA_LINTERS = frozenset({"ruff", "flake8", "pylint", "mypy"})


def _ruff_notebooks(command: Command, facts: Facts) -> Run | None:
    return analysed(advisory=ruff_fixes(command, facts)) if _lints_notebooks(command) else None


def _lints_notebooks(command: Command) -> bool:
    """`ruff check` or its pre-commit hooks, or nbQA running a linter on the cells (`nbqa ruff`, not `nbqa ruff
    format`)."""
    if ruff_check(command):
        return True
    argv = resolved(command)
    return (
        program(argv) == "nbqa" and argv[1:2] in {(tool,) for tool in _NBQA_LINTERS} and argv[1:3] != ("ruff", "format")
    )


RUFF_CHECK = analyzer(
    name="ruff check",
    languages=JUPYTER_ONLY,
    how="ruff check notebooks (or nbqa ruff, nbqa flake8, nbqa pylint)",
    analyses=_ruff_notebooks,
    rules=defined_by(named=("ruff.toml", ".ruff.toml"), settings=("ruff",)),
    reads=("ruff",),
)


# --- Outputs ---------------------------------------------------------------------------------------------------------

CHECKPOINTS = BuildOutput(
    languages=JUPYTER_ONLY,
    name="Jupyter's checkpoints (.ipynb_checkpoints/)",
    globs=ignored_at_top_level(r"\.ipynb_checkpoints"),
    paths=directories(".ipynb_checkpoints"),
    hint="consider ignoring .ipynb_checkpoints/",
    artifacts=(".ipynb_checkpoints/",),
)
