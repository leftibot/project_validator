"""JSON Schemas (Draft 2020-12) for the validator's JSON outputs (upstream #467), one self-contained schema per
`emptyproof.cli.JSON_FORMATS` entry (`results.schema.json`). A format change bumps its `version` and schema
together. Shipped for consumers; the validator never reads them."""

from __future__ import annotations

import json
from importlib.resources import files

_FOLDER = files(__name__)
_SUFFIX = ".schema.json"


def names() -> tuple[str, ...]:
    """Each schema's name: the format it describes."""
    return tuple(sorted(item.name.removesuffix(_SUFFIX) for item in _FOLDER.iterdir() if item.name.endswith(_SUFFIX)))


def schema(name: str) -> dict[str, object]:
    """The schema `name` (see `names`)."""
    found: dict[str, object] = json.loads(_FOLDER.joinpath(name + _SUFFIX).read_text(encoding="utf-8"))
    return found


__all__ = ["names", "schema"]
