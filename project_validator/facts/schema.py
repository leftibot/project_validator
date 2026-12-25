"""Schema tool aspects: validating documents against schemas (`schema`, e.g. check-jsonschema), checking the
schemas' examples (`examples`, e.g. `ajv test`), and checking for breaking changes (`compatibility`, e.g. `buf
breaking`)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from project_validator.facts import Command, Setting, resolved
from project_validator.facts.tools import Claim, Run, Tool, aspect_tool, provided

SCHEMA = "schema"
VALIDATES = "validates"
EXAMPLES = "examples"
CHECKED = "checked"
COMPATIBILITY = "compatibility"
BREAKING = "breaking"

# A path component naming examples, e.g. `examples/valid/*.json`.
_EXAMPLE_PATH = re.compile(r"(?:^|/)(?:examples?|samples?|valid|invalid)(?:/|$)", re.IGNORECASE)


def validator(*, name: str, languages: frozenset[str], how: str, validates: Claim, reads: tuple[str, ...] = ()) -> Tool:
    """A schema validator for documents in `languages`: `how` to run it."""
    return aspect_tool(SCHEMA, VALIDATES, name=name, languages=languages, how=how, claims=validates, reads=reads)


def validated(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(SCHEMA, VALIDATES, read=read, heuristic=heuristic)


def example_checker(
    *, name: str, languages: frozenset[str], how: str, checks: Claim, reads: tuple[str, ...] = ()
) -> Tool:
    """A checker of the schema examples of `languages`: `how` to run it."""
    return aspect_tool(EXAMPLES, CHECKED, name=name, languages=languages, how=how, claims=checks, reads=reads)


def examples_checked(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(EXAMPLES, CHECKED, read=read, heuristic=heuristic)


def compatibility_checker(
    *, name: str, languages: frozenset[str], how: str, checks: Claim, reads: tuple[str, ...] = ()
) -> Tool:
    """A checker of `languages` schemas for breaking changes since the last release: `how` to run it."""
    return aspect_tool(COMPATIBILITY, BREAKING, name=name, languages=languages, how=how, claims=checks, reads=reads)


def compatibility_checked(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(COMPATIBILITY, BREAKING, read=read, heuristic=heuristic)


def names_examples(command: Command) -> bool:
    """Whether a command's arguments name an examples directory, as a validator run on examples does."""
    return any(not word.startswith("-") and _EXAMPLE_PATH.search(word) for word in resolved(command)[1:])


__all__ = [
    "BREAKING",
    "CHECKED",
    "COMPATIBILITY",
    "EXAMPLES",
    "SCHEMA",
    "VALIDATES",
    "compatibility_checked",
    "compatibility_checker",
    "example_checker",
    "examples_checked",
    "names_examples",
    "validated",
    "validator",
]
