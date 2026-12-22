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


def outermost_first(path: str) -> tuple[int, str]:
    """A sort key putting shallower paths first, then by name (`CMakeLists.txt` before `src/CMakeLists.txt`)."""
    return path.count("/"), path


__all__ = ["directory_of", "joined", "outermost_first"]
