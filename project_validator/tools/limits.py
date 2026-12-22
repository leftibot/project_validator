"""lizard, a multi-language function length limiter (`function_length_limiters`)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import pairwise

from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.limits import FUNCTION_LENGTH, LIMITS, limited, no_limit
from project_validator.facts.numbers import number
from project_validator.facts.tools import Definition, Run, Tool

SUGGESTED_LIZARD = "lizard --length 30"

# A lizard length limit: `-L 30`, `--length=30`, `-T length=30`, `-Tnloc=30`. Options are case-sensitive (`-l` picks a
# language). lizard's default of 1000 lines is no real limit.
_LENGTH_THRESHOLD = re.compile(r"(?:length|nloc)=(.+)")


def _limits(argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """The function length limits in lizard's arguments, as (as given, value)."""
    for word, following in pairwise((*argv, "")):
        name, equals, value = word.partition("=")
        given = value if equals else following
        if name in ("-L", "--length"):
            yield (f"{name} {given}", given)
        elif word.startswith("-L") and word[2:]:
            yield (word, word[2:])
        elif name in ("-T", "--Threshold") and (found := _LENGTH_THRESHOLD.fullmatch(given)):
            yield (f"{name} {given}", found[1])
        elif word.startswith("-T") and (found := _LENGTH_THRESHOLD.fullmatch(word[2:])):
            yield (word, found[1])


def _lizard(command: Command, _facts: Facts) -> Run | None:
    """lizard limits function length when given a limit; an unreachable limit counts as none (upstream #477), and
    one that is no number (`-L $LIMIT`) leaves it unknown (#812)."""
    argv = resolved(command)
    if not starts_with(argv, ("lizard",)):
        return None
    found = [(given, number(value)) for given, value in _limits(argv)]
    limits = [(given, value) for given, value in found if value is not None]
    unread = ", ".join(given for given, value in found if value is None) if not limits else ""
    return limited(active=bool(limits), unlimited=no_limit(limits), unread=unread)


def function_length_limiters(languages: frozenset[str]) -> tuple[Tool, ...]:
    """lizard, as a function length limiter of `languages`."""
    return (
        Tool(
            name="lizard",
            languages=languages,
            can={FUNCTION_LENGTH: {LIMITS: SUGGESTED_LIZARD}},
            claims=_lizard,
            definitions={FUNCTION_LENGTH: Definition(found=lambda _facts: (), describe="a --length limit")},
        ),
    )


__all__ = ["SUGGESTED_LIZARD", "function_length_limiters"]
