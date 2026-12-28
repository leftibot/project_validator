"""Cython (upstream #925): `.pyx`, `.pxd` and `.pxi` sources, judged by cython-lint in CI; its tests are Python's."""

from __future__ import annotations

import unittest

from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Result, Status
from project_validator.ecosystems.cython import CYTHON_ECOSYSTEM
from tests.support import ci, make_context, temp_project

PROJECT = {
    "pyproject.toml": "[project]\nname = 'fast'\n",
    "src/fast/__init__.py": "from .core import add\n",
    "src/fast/core.pyx": "def add(int a, int b):\n    return a + b\n",
    "src/fast/core.pxd": "cdef int twice(int a)\n",
    "src/fast/shared.pxi": "DEF SIZE = 4\n",
}


class CythonTests(unittest.TestCase):
    def test_its_sources_are_recognised(self) -> None:
        with temp_project(PROJECT) as root:
            languages = make_context(root).structure.languages
        self.assertEqual(languages, frozenset({"Cython", "Python"}))

    def _cython(self, line: str) -> Result:
        """static-analysis's result for the Cython code, CI running `line`."""
        with temp_project({**PROJECT, **ci(line)}) as root:
            result = static_analysis.run(make_context(root))
        [place] = [place for place in result.places if place.ecosystem == CYTHON_ECOSYSTEM.label]
        return place.result

    def test_cython_lint_is_its_static_analyzer(self) -> None:
        for line in (
            "cython-lint src",
            "cython-lint --max-line-length 100 src/fast/core.pyx src/fast/core.pxd src/fast/shared.pxi",
        ):
            with self.subTest(line=line):
                result = self._cython(line)
                self.assertEqual(result.status, Status.PASS, result.message)
                self.assertIn("cython-lint", result.message)
        missing = self._cython("pytest")
        self.assertEqual(missing.status, Status.FAIL)
        self.assertIn("cython-lint", " ".join(missing.details))
