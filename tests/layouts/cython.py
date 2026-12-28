"""Kinds of Cython project, for tests that run a check in every layout: Cython modules alone (a Python package's
`pyproject.toml` brings Python's checks too)."""

from __future__ import annotations

from tests.layouts.model import ProjectLayout

LAYOUTS = (
    ProjectLayout(
        name="Cython modules",
        files={
            "src/fast/core.pyx": "def add(int a, int b):\n    return a + b\n",
        },
        languages=frozenset({"Cython"}),
        build_systems=frozenset(),
    ),
)
