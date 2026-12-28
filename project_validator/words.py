"""Shared wording, so a count or a folder reads the same in every message and view."""

from __future__ import annotations

import re
from collections.abc import Iterable

# A Markdown code span in the validator's wording: `|| true`.
CODE = re.compile(r"`([^`\n]+)`")


def _named(count: int, noun: str, plural: str | None) -> str:
    return noun if count == 1 else plural or f"{noun}s"


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """`1 file`, `3 files`: a count and its noun, singular only for one."""
    return f"{count} {_named(count, noun, plural)}"


def thousands(count: int, noun: str, plural: str | None = None) -> str:
    """`1 fact`, `1,500 facts`: `counted`, with the thousands of a large count grouped."""
    return f"{count:,} {_named(count, noun, plural)}"


def every(count: int, noun: str, plural: str | None = None) -> str:
    """`1 file`, `all 3 files`: the whole of what was counted; `all` is said only of two or more."""
    said = counted(count, noun, plural)
    return said if count == 1 else f"all {said}"


def share(part: int, whole: int, noun: str, plural: str | None = None) -> str:
    """`2 of 3 files`: a part of what was counted; one of one is just `1 file`."""
    return counted(1, noun) if part == whole == 1 else f"{part} of {counted(whole, noun, plural)}"


def folder(directory: str, *, slash: bool = True) -> str:
    """A folder's name: `the root` for ".", else `src/app/` (`src/app` with `slash=False`, as units are named)."""
    if directory == ".":
        return "the root"
    return f"{directory}/" if slash else directory


def plain(text: str) -> str:
    """`text` without Markdown code marks, for plain-text views."""
    return CODE.sub(r"\1", text)


def together(names: Iterable[str]) -> str:
    """`C and C++`, `C, C++ and Fortran`: names in one label, each once (#738)."""
    found = list(dict.fromkeys(names))
    return f"{', '.join(found[:-1])} and {found[-1]}" if len(found) > 1 else next(iter(found), "")


__all__ = ["CODE", "counted", "every", "folder", "plain", "share", "thousands", "together"]
