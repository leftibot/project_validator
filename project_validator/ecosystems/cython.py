"""Cython (upstream #925): `.pyx` modules, `.pxd` declarations and `.pxi` includes, built by the Python package
around them, judged by cython-lint in CI. Its tests are the Python package's."""

from __future__ import annotations

from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.tools import defined_by, starts, when

CYTHON = "Cython"
CYTHON_ONLY = frozenset({CYTHON})

CYTHON_ECOSYSTEM = Ecosystem(
    label="Cython",
    links={"Cython": "https://cython.org/", "cython-lint": "https://github.com/MarcoGorelli/cython-lint"},
    languages=CYTHON_ONLY,
    source_suffixes={".pyx": CYTHON, ".pxd": CYTHON, ".pxi": CYTHON},
)

# cython-lint: pycodestyle's checks and unused names, worth running with its defaults.
CYTHON_LINT = analyzer(
    name="cython-lint",
    languages=CYTHON_ONLY,
    how="cython-lint .",
    analyses=when(starts(("cython-lint",)), analysed),
    rules=defined_by(),
)
