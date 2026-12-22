"""Project paths: one joined in a folder, normalised, and a path's folder (#858)."""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath


def joined(directory: str | None, path: str) -> str:
    """`path` in `directory`, relative to the project root and normalised (`./tsconfig.json` is `tsconfig.json`;
    `sub` and `../src` give `src`, #858); a folder's trailing `/` goes. "" stays "". An absolute folder or path stays
    absolute: outside the project."""
    if directory and directory != ".":
        path = posixpath.join(directory, path)
    if not path:
        return path
    return posixpath.normpath(path)


def directory_of(path: str) -> str:
    """The folder holding `path` ("." for one at the root)."""
    return str(PurePosixPath(path).parent)


__all__ = ["directory_of", "joined"]
