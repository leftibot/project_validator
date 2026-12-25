"""Policy tables (upstream #440): the judgement calls behind the score and unknowns, as TOML in `policy/`.

They live apart from the code, which only loads and applies them, so they can be reviewed on their own. Every TOML
file there is a table (upstream #540) and opens with a comment saying what it holds. Projects cannot override them,
or they could change their own score. Changing a scored table (`SCORED`) changes the score, so bump
`score.SCORE_VERSION`; a test ties the two together through `digest`.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any

_FOLDER = files("project_validator") / "policy"


def tables(folder: Traversable) -> tuple[str, ...]:
    """The names of the tables in `folder`, its TOML files, sorted."""
    return tuple(sorted(entry.name.removesuffix(".toml") for entry in folder.iterdir() if entry.name.endswith(".toml")))


TABLES = tables(_FOLDER)
# The tables whose numbers decide the score.
SCORED = ("causes", "diagnostics", "score", "strength", "test_idioms", "warning_cores")


def _text(name: str) -> str:
    if name not in TABLES:
        raise KeyError(f"no policy table {name!r}: one of {', '.join(TABLES)}")
    # Read from the package's folder without importing the policies, which import most of the validator.
    return (_FOLDER / f"{name}.toml").read_text(encoding="utf-8")


@cache
def load(name: str) -> Mapping[str, Any]:
    """The table `name` (one of `TABLES`), read once."""
    return tomllib.loads(_text(name))


def digest_text(text: str) -> str:
    """A digest of a table's text that a checkout's line endings do not change."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()[:16]


def digest(*names: str) -> str:
    """One digest of the tables `names`, in that order."""
    return digest_text("".join(_text(name) for name in names))


__all__ = ["SCORED", "TABLES", "digest", "digest_text", "load"]
