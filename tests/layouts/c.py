"""Kinds of C project, for tests that run a check in every layout."""

from __future__ import annotations

from tests.layouts.model import ProjectLayout

C = frozenset({"C"})
# A layout declares no dependencies, so there are none to audit (#734).
NOTHING_DECLARED = frozenset({"dependency-audit"})

# CMake files have no project() or settings, so the files a test adds decide what is checked.
LAYOUTS = (
    ProjectLayout(
        name="CMake C",
        files={"CMakeLists.txt": "", "src/main.c": "", "include/app.h": ""},
        languages=C,
        build_systems=frozenset({"CMake"}),
        skipped=NOTHING_DECLARED,
    ),
    ProjectLayout(
        name="Meson C",
        files={"meson.build": "project('app', 'c')\n", "src/main.c": ""},
        languages=C,
        build_systems=frozenset({"Meson"}),
        skipped=NOTHING_DECLARED,
    ),
)
