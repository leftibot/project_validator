"""The Jupyter profile: notebooks as a format, parsed, run as tests, formatted and linted."""

from __future__ import annotations

import json
import unittest

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.data_wellformed import data_wellformed
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.core import Result, Status
from project_validator.ecosystems.jupyter import JUPYTER_ECOSYSTEM, NOTEBOOK_PARSER, code_cell_lines
from project_validator.facts.wellformed import ParseError
from tests.layouts.jupyter import PRICES, notebook
from tests.support import LayoutTestCase, ci, make_context, temp_project, uses

LAYOUT = "Jupyter notebooks"


def _problem(text: str) -> str:
    try:
        NOTEBOOK_PARSER.parse("n.ipynb", text.encode())
    except ParseError as error:
        return error.message
    return ""


class RecognitionAndParsingTests(unittest.TestCase):
    def test_notebooks_are_the_format_and_parse_as_notebooks(self) -> None:
        with temp_project({"notebooks/prices.ipynb": PRICES, "analysis.py": "x = 1\n"}) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.formats), (frozenset({"Python"}), frozenset({"Jupyter"})))
        self.assertEqual(structure.recognised_by["Jupyter"], (".ipynb files",))
        self.assertEqual((JUPYTER_ECOSYSTEM.kind, JUPYTER_ECOSYSTEM.toolchain), ("format", None))
        self.assertEqual(_problem(notebook("x = 1\n")), "")
        self.assertEqual(_problem('{"nbformat": 4}'), "not a notebook: no cells")
        self.assertEqual(_problem('{"cells": []}'), "not a notebook: no nbformat version")
        self.assertEqual(_problem("[]"), "not a notebook: the document is not an object")
        self.assertEqual(_problem('{"cells": [}'), "Expecting value")

    def test_ci_usage(self) -> None:
        for text in ("jupyter nbconvert --execute n.ipynb", "papermill in.ipynb out.ipynb", "nbqa ruff notebooks"):
            with self.subTest(text=text):
                self.assertTrue(uses(JUPYTER_ECOSYSTEM, text))
        self.assertFalse(uses(JUPYTER_ECOSYSTEM, "pytest"))


class JupyterTests(LayoutTestCase, layout=LAYOUT):
    def test_the_notebooks_run_as_tests(self) -> None:
        for line in (
            "pytest --nbmake notebooks",
            "pytest --nbval-lax notebooks",
            "jupyter nbconvert --to notebook --execute notebooks/prices.ipynb",
            "jupyter execute notebooks/prices.ipynb",
            "papermill notebooks/prices.ipynb /tmp/out.ipynb",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    self._run(tests_run, ci(line)),
                    Result.passed("notebooks (*.ipynb): 1 file, run by notebook execution"),
                )
        # pytest without the plugin, or a conversion without executing, runs no notebook.
        for line in ("pytest tests", "jupyter nbconvert --to html notebooks/prices.ipynb"):
            with self.subTest(line=line):
                self.assertEqual(self._run(tests_run, ci(line)).status, Status.FAIL)

    def test_ruff_and_nbqa_format_and_lint_the_notebooks(self) -> None:
        for line in ("ruff format --check notebooks", "nbqa black --check notebooks", "nbqa ruff format --check ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.PASS)
        for line in ("ruff format notebooks", "nbqa black notebooks", "nbqa black --diff notebooks"):
            with self.subTest(line=line):
                self.assertEqual(self._run(code_formatting, ci(line)).status, Status.FAIL)
        for line in ("ruff check notebooks", "nbqa ruff notebooks", "nbqa flake8 notebooks", "nbqa pylint notebooks"):
            with self.subTest(line=line):
                self.assertEqual(self._run(static_analysis, ci(line)), Result.passed("ruff check runs"))
        configured = {"ruff.toml": "line-length = 100\n", **ci("ruff check notebooks")}
        self.assertEqual(self._run(static_analysis, configured), Result.passed("ruff check (ruff.toml) runs"))
        for line in ("nbqa ruff format --check .", "nbqa isort notebooks", "ruff format --check notebooks"):
            with self.subTest(line=line):
                self.assertEqual(self._run(static_analysis, ci(line)).status, Status.FAIL)

    def test_ruff_s_pre_commit_hooks_read_notebooks_from_v0_6_0(self) -> None:
        def hooks(rev: str, *ids: str) -> dict[str, str]:
            listed = "".join(f"      - id: {hook}\n" for hook in ids)
            repo = f"  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: {rev}\n    hooks:\n{listed}"
            return {".pre-commit-config.yaml": f"repos:\n{repo}", **ci("pre-commit run --all-files")}

        for rev in ("v0.6.0", "v0.14.0", "0.6.0", "abc1234"):
            with self.subTest(rev=rev):
                self.assertEqual(self._run(code_formatting, hooks(rev, "ruff-format")).status, Status.PASS)
                for hook in ("ruff", "ruff-check"):
                    self.assertEqual(self._run(static_analysis, hooks(rev, hook)), Result.passed("ruff check runs"))
        for rev in ("v0.5.7", "v0.1.0"):  # ruff-pre-commit's hooks read notebooks from v0.6.0
            with self.subTest(rev=rev):
                self.assertEqual(self._run(code_formatting, hooks(rev, "ruff-format")).status, Status.FAIL)
                self.assertEqual(self._run(static_analysis, hooks(rev, "ruff", "ruff-check")).status, Status.FAIL)
        # A hook's own types decide: ruff-pre-commit's README added `jupyter` before v0.6.0, and leaves it out after.
        for rev, types, status in (
            ("v0.5.7", "[python, pyi, jupyter]", Status.PASS),
            ("v0.5.7", "[]", Status.PASS),  # an empty `types_or` filters nothing
            ("v0.6.0", "[python, pyi]", Status.FAIL),
        ):
            with self.subTest(rev=rev, types=types):
                typed = hooks(rev, "ruff")
                typed[".pre-commit-config.yaml"] += f"        types_or: {types}\n"
                self.assertEqual(self._run(static_analysis, typed).status, status)

    def test_the_checkpoints_are_ignored_and_never_committed(self) -> None:
        self.assertEqual(self._run(vcs_ignore, {".gitignore": ".ipynb_checkpoints/\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "**/.ipynb_checkpoints\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.log\n"}).status, Status.WARN)
        # A committed checkpoint is a committed build output; the bare fixture's files are tracked by git.
        self.assertEqual(self._run(data_wellformed, {}), Result.passed("1 Jupyter file parses"))


class CodeCellLinesTests(unittest.TestCase):
    """The failsafe counts a notebook's code cells, not its outputs or Markdown (docs/rules.md section 3)."""

    def test_only_code_cells_count(self) -> None:
        cells = [
            {"cell_type": "code", "source": ["x = 1\n", "y = 2\n"], "outputs": [{"text": "a\n" * 50}]},
            {"cell_type": "markdown", "source": ["# A\n", "b\n"]},
            {"cell_type": "code", "source": "z = 3\nw = 4\nv = 5"},
        ]
        self.assertEqual(code_cell_lines(json.dumps({"cells": cells, "nbformat": 4}).encode()), 5)

    def test_what_is_no_notebook_counts_nothing(self) -> None:
        for data in (b"{", b"[]", b'{"cells": 1}', b'{"cells": [1, {"cell_type": "code", "source": 2}]}', b"\xff"):
            with self.subTest(data=data):
                self.assertEqual(code_cell_lines(data), 0)
