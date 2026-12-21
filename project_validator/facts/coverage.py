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
) -> Run:
    """A run measuring the non-None `granularities`, reporting `reported` and gating `gated` (each implies the rungs
    below). `ungated` says why a given threshold gates nothing (see `floors`)."""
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
    return replace(provided(COVERAGE, *reached, read=read, heuristic=heuristic), ungated=ungated)


def reported(
    *granularities: Granularity | None,
    gated: Iterable[Granularity | None] = (),
    read: Iterable[Setting | str] = (),
    heuristic: bool = False,
    ungated: str = "",
) -> Run:
    """A run reporting the non-None `granularities` and gating `gated`."""
    return measured(reported=granularities, gated=gated, read=read, heuristic=heuristic, ungated=ungated)


def floors(given: Iterable[tuple[str, object]]) -> tuple[bool, str]:
    """Whether any threshold in `given` ((as given, value)) can fail a run, and which ones cannot (upstream #477).

    A threshold gates if above the floor in policy/thresholds.toml or not a number (`$MINIMUM`); a floor of 0 passes
    anything.
    """
    given = tuple(given)
    floor = policy_tables.load("thresholds")["coverage"]["no_floor_at_or_below"]
    low = [found for found, value in given if (number := _percent(value)) is not None and number <= floor]
    return len(low) < len(given), ", ".join(low)


def _percent(value: object) -> float | None:
    try:
        return float(str(value).strip().removesuffix("%"))
    except ValueError:
        return None


def thresholds(argv: tuple[str, ...], option: str) -> list[tuple[str, object]]:
    """The thresholds `option` gives in `argv`, as (as given, value): `("--fail-under=0", "0")`."""
    values = option_values(argv, option)
    return [(f"{option}={value}", value) for value in values] or ([(option, "")] if has_option(argv, option) else [])


def gated_on(given: Iterable[tuple[Granularity, str, object]]) -> tuple[tuple[Granularity, ...], str]:
    """The granularities thresholds ((granularity, as given, value)) gate (see `floors`), and why low floors do not."""
    found = tuple(given)
    gated: list[Granularity] = []
    low: list[str] = []
    for granularity in dict.fromkeys(granularity for granularity, _, _ in found):
        gates_on, why = floors((shown, value) for kind, shown, value in found if kind is granularity)
        gated += [granularity] if gates_on else []
        low += [why] if why else []
    return tuple(gated), ", ".join(low)


def gated_by(argv: tuple[str, ...], gates: Mapping[str, Granularity]) -> tuple[tuple[Granularity, ...], str]:
    """The granularities gated by the threshold options in `argv` (see `gated_on`)."""
    return gated_on(
        (granularity, *found) for option, granularity in gates.items() for found in thresholds(argv, option)
    )


def gated_settings(given: Iterable[tuple[Granularity, Setting]]) -> tuple[tuple[Granularity, ...], str]:
    """The granularities thresholds in settings gate (see `gated_on`), each shown as `key: value`."""
    return gated_on((granularity, f"{setting.key}: {setting.value}", setting.value) for granularity, setting in given)


__all__ = [
    "COVERAGE",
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
