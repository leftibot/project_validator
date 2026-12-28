"""Parsing the project's TOML and JSON files: the one place that calls the parsers (ruff TID251 bans them elsewhere).

`load_*` raise `ValueError` for a file that does not parse; `read_*` return it as `Unreadable`, so a caller can't take
it for "none".
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass

from project_validator import yaml_support
from project_validator.facts import Origin, Unknown
from project_validator.text import strip_json_comments


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A file that does not parse, with the parser's error."""

    error: ValueError

    def unknown(self, path: str, subject: str) -> Unknown:
        """What it stands for when the commands a CI step runs come from it."""
        return Unknown(origin=Origin(path=path), subject=subject, reason=str(self.error), hides="commands")


def load_toml(text: str) -> dict[str, object]:
    return tomllib.loads(text)


def read_toml(text: str) -> dict[str, object] | Unreadable:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return Unreadable(error)


def load_json(text: str, *, comments: bool = False) -> object:
    """A JSON document (JSONC with `comments`)."""
    return json.loads(strip_json_comments(text) if comments else text)


def read_json(text: str, *, comments: bool = False) -> object:
    try:
        return load_json(text, comments=comments)
    except ValueError as error:
        return Unreadable(error)


def read_mapping(text: str) -> Mapping[str, object] | None:
    """A JSON or YAML document that is a mapping (a descriptor, an API description); None if it does not parse or is
    no mapping (#913)."""
    document = read_json(text)
    if isinstance(document, Unreadable):
        try:
            document = yaml_support.load(text)
        except yaml_support.YamlError:
            return None
    return document if isinstance(document, dict) else None


def nested(document: object, *keys: str) -> object:
    """The value at `keys` in nested tables; None when one is missing."""
    for key in keys:
        document = document.get(key) if isinstance(document, Mapping) else None
    return document


def table_at(document: object, *keys: str) -> Mapping[str, object]:
    """The table at `keys`; empty when missing or not a table."""
    found = nested(document, *keys)
    return found if isinstance(found, Mapping) else {}


__all__ = ["Unreadable", "load_json", "load_toml", "nested", "read_json", "read_mapping", "read_toml", "table_at"]
