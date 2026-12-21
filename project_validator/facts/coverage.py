"""Coverage as a tool aspect: each granularity at a rung, measured, reported (visible to people or a service) or
gated (CI fails below a threshold).

Levels are written `branch` (measured), `branch reported` or `branch gated`; each rung includes those below.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import replace

from project_validator import policy_tables
from project_validator.facts import Setting
from project_validator.facts.arguments import has_option, option_values
from project_validator.facts.numbers import not_numbers, number
from project_validator.facts.tools import Claim, Levels, Run, Tool, provided

COVERAGE = "coverage"


class Granularity(enum.StrEnum):
    """What a coverage measurement counts, from coarsest to finest.

    `path` covers combinations of decisions: path, prime path, condition and MC/DC coverage.
    """

    LINE = "line"
    STATEMENT = "statement"
    REGION = "region"
    BRANCH = "branch"
    PATH = "path"

    @property
    def rank(self) -> int:
        return tuple(Granularity).index(self)


def coverage_tool(
    *,
    name: str,
    languages: frozenset[str],
    can: Mapping[Granularity, str],
    measures: Claim,
    reads: tuple[str, ...] = (),
    gates: Mapping[Granularity, str] | None = None,
) -> Tool:
    """A coverage tool: `can` maps each granularity to how to ask for it, `gates` to how to give it a threshold that
    fails the run (its gated level)."""
    levels = {str(granularity): how for granularity, how in can.items()}
    gated = {level(granularity, Rung.GATED): how for granularity, how in (gates or {}).items()}
    return Tool(name=name, languages=languages, can={COVERAGE: levels | gated}, claims=measures, reads=reads)


class Rung(enum.StrEnum):
    """How far a run takes a granularity: measured, reported, or gated by a threshold."""

    MEASURED = "measured"
    REPORTED = "reported"
    GATED = "gated"

    @property
    def rank(self) -> int:
        return tuple(Rung).index(self)


def level(granularity: Granularity, rung: Rung) -> str:
    """The level name for `granularity` at `rung`: `branch`, `branch reported`, `branch gated`."""
    return str(granularity) if rung is Rung.MEASURED else f"{granularity} {rung}"


def rung_of(levels: Levels, granularity: Granularity) -> Rung | None:
    """The highest rung `levels` reach for `granularity`; None if not measured."""
    return next((rung for rung in reversed(Rung) if level(granularity, rung) in levels), None)


def measured(
    *granularities: Granularity | None,
    reported: Iterable[Granularity | None] = (),
    gated: Iterable[Granularity | None] = (),
    read: Iterable[Setting | str] = (),
    heuristic: bool = False,
    ungated: str = "",
    unread: str = "",
) -> Run:
    """A run measuring the non-None `granularities`, reporting `reported` and gating `gated` (each implies the rungs
    below). `ungated` says why a given threshold gates nothing, `unread` which ones are no number (see `floors`)."""
    by_rung = {Rung.GATED: tuple(gated), Rung.REPORTED: tuple(reported), Rung.MEASURED: granularities}
    reached: list[str] = []
    for rung, found in by_rung.items():
        reached += [
            level(granularity, lower)
            for granularity in found
            if granularity
            for lower in Rung
            if lower.rank <= rung.rank
        ]
    run = provided(COVERAGE, *reached, read=read, heuristic=heuristic)
    return replace(run, ungated=ungated, unsettled=not_numbers("a threshold fails CI", filter(None, [unread])))


def reported(
    *granularities: Granularity | None,
    gated: Iterable[Granularity | None] = (),
    read: Iterable[Setting | str] = (),
    heuristic: bool = False,
    ungated: str = "",
    unread: str = "",
) -> Run:
    """A run reporting the non-None `granularities` and gating `gated`."""
    return measured(reported=granularities, gated=gated, read=read, heuristic=heuristic, ungated=ungated, unread=unread)


def floors(given: Iterable[tuple[str, object]]) -> tuple[bool, str, str]:
    """Whether any threshold in `given` ((as given, value)) can fail a run, which ones cannot (upstream #477), and,
    when none can, which are no number (`$MINIMUM`, a bare `--fail-under`: not known, #812).

    A threshold gates if above the floor in policy/thresholds.toml; a floor of 0 passes anything.
    """
    numbers = [(found, number(value)) for found, value in given]
    floor = policy_tables.load("thresholds")["coverage"]["no_floor_at_or_below"]
    gates = any(value is not None and value > floor for _, value in numbers)
    low = ", ".join(found for found, value in numbers if value is not None and value <= floor)
    return gates, low, "" if gates else ", ".join(found for found, value in numbers if value is None)


def thresholds(argv: tuple[str, ...], option: str) -> list[tuple[str, object]]:
    """The thresholds `option` gives in `argv`, as (as given, value): `("--fail-under=0", "0")`."""
    values = option_values(argv, option)
    return [(f"{option}={value}", value) for value in values] or ([(option, "")] if has_option(argv, option) else [])


type Gates = tuple[tuple[Granularity, ...], str, str]  # gated, why low ones gate nothing, which are no number


def gated_on(given: Iterable[tuple[Granularity, str, object]]) -> Gates:
    """The granularities thresholds ((granularity, as given, value)) gate (see `floors`), why low floors do not, and
    which of the others are no number."""
    found = tuple(given)
    gated: list[Granularity] = []
    low: list[str] = []
    unread: list[str] = []
    for granularity in dict.fromkeys(granularity for granularity, _, _ in found):
        gates_on, why, unknown = floors((shown, value) for kind, shown, value in found if kind is granularity)
        gated += [granularity] if gates_on else []
        low += [why] if why else []
        unread += [unknown] if unknown else []
    return tuple(gated), ", ".join(low), ", ".join(unread)


def gated_by(argv: tuple[str, ...], gates: Mapping[str, Granularity]) -> Gates:
    """The granularities gated by the threshold options in `argv` (see `gated_on`)."""
    return gated_on(
        (granularity, *found) for option, granularity in gates.items() for found in thresholds(argv, option)
    )


def gated_settings(given: Iterable[tuple[Granularity, Setting]]) -> Gates:
    """The granularities thresholds in settings gate (see `gated_on`), each shown as `key: value`."""
    return gated_on((granularity, f"{setting.key}: {setting.value}", setting.value) for granularity, setting in given)


__all__ = [
    "COVERAGE",
    "Gates",
    "Granularity",
    "Rung",
    "coverage_tool",
    "floors",
    "gated_by",
    "gated_on",
    "gated_settings",
    "level",
    "measured",
    "reported",
    "rung_of",
    "thresholds",
]
