"""Gitignore matching by pathspec, which follows git's own rules.

pathspec is required, but imported guardedly so a missing install is reported instead of crashing.
"""

from __future__ import annotations

import importlib
from functools import cache
from types import ModuleType
from typing import Any

MISSING_MESSAGE = (
    "pathspec >= 0.12 is required (python3 -m pip install pathspec, or the distro's python3-pathspec package)"
)


def _import_pathspec() -> ModuleType | None:
    try:
        return importlib.import_module("pathspec")
    except ImportError:
        return None


_pathspec = _import_pathspec()


def available() -> bool:
    return _pathspec is not None


@cache
def _spec(glob: str) -> Any:
    if _pathspec is None:
        raise RuntimeError(MISSING_MESSAGE)
    return _pathspec.GitIgnoreSpec.from_lines([glob])


def ignores(glob: str, path: str) -> bool:
    """Whether top-level gitignore entry `glob` ignores `path` (a directory if it ends in "/") or a parent of it."""
    return bool(_spec(glob).match_file(path))
