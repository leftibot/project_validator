"""The files each linter of super-linter or MegaLinter reads (upstream #565), as a `Command.included` selection.

File types come from `policy/linter_files.toml`, narrowed by the runner's filters. A run is credited only for the
languages it selects (see `facts.tools`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from emptyproof import policy_tables
from emptyproof.facts import Selection
from emptyproof.facts.expansion import UnreadableInput
from emptyproof.facts.tools import GLOB, REGEX

_TABLE = policy_tables.load("linter_files")
MEGALINTER_FILES: Mapping[str, Mapping[str, Any]] = _TABLE["megalinter"]
SUPER_LINTER_FILES: Mapping[str, Mapping[str, Any]] = _TABLE["super_linter"]


def _checked(pattern: str, name: str) -> str:
    try:
        re.compile(pattern)
    except re.error as error:
        raise UnreadableInput(f"its {name} {pattern!r} is no regular expression ({error})") from error
    return pattern


def _types(entry: Mapping[str, Any]) -> Selection:
    """The files of `entry`'s types: a glob per extension, plus its names matched in full."""
    extensions = tuple((".", f"*{found}", GLOB) for found in entry.get("extensions", ()))
    names = "|".join(f"(?:{found})" for found in entry.get("names", ()))
    return (*extensions, *(((".", f"(?:^|/)(?:{names})$", REGEX),) if names else ()))


def selection(
    entry: Mapping[str, Any] | None, *, include: Iterable[tuple[str, str]] = (), exclude: Iterable[tuple[str, str]] = ()
) -> tuple[Selection, Selection]:
    """The files a linter reads, as (included, excluded).

    Included are `entry`'s types (all if None). Filters are (setting name, regex) searched anywhere in the path; an
    `include` filter excludes what it does not match. A regex that does not compile raises `UnreadableInput`.
    """
    unmatched = tuple((".", f"^(?!.*?(?:{_checked(pattern, name)}))", REGEX) for name, pattern in include if pattern)
    excluded = tuple((".", _checked(pattern, name), REGEX) for name, pattern in exclude if pattern)
    return (_types(entry) if entry is not None else ()), (*unmatched, *excluded)


__all__ = ["MEGALINTER_FILES", "SUPER_LINTER_FILES", "selection"]
