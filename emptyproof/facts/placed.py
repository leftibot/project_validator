"""Give facts read from YAML a span in the file.

Readers name a place by its YAML keys (`("jobs", "test", "steps", 3, "run")`); `Placed` turns that into a span on the
fact's origin and on its `via` commands. Facts not from YAML, already placed, or with a missing place are unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from emptyproof import yaml_support
from emptyproof.facts import Command, Fact, Origin
from emptyproof.parsing import Span

_YAML = (".yml", ".yaml")


class Placed:
    """Places facts, reading each YAML file once (`read` returns its text, or None when absent)."""

    def __init__(self, read: Callable[[str], str | None]) -> None:
        self.read = read
        self.places: dict[str, Callable[[yaml_support.Place], Span | None]] = {}

    def fact(self, fact: Fact) -> Fact:
        origin = self.origin(fact.origin)
        if isinstance(fact, Command) and fact.via:
            return replace(fact, origin=origin, via=tuple(map(self.origin, fact.via)))
        return fact if origin is fact.origin else replace(fact, origin=origin)

    def origin(self, origin: Origin) -> Origin:
        if origin.span is not None or not origin.at or not origin.path.endswith(_YAML):
            return origin
        if origin.path not in self.places:
            self.places[origin.path] = yaml_support.places(self.read(origin.path) or "")
        span = self.places[origin.path](origin.at)
        return origin if span is None else replace(origin, span=span)


__all__ = ["Placed"]
