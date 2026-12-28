"""A tool's strength (upstream #295): how much of it is left on, 0 to 1, after configuration and code suppressions.

    strength = max(0, 1 - weights of what the configuration turns off - density of suppressions in the code)

A slot fills as far as its strongest tool is strong; the gate is in place only at `COVERED` or above. Its extra credit
scales with strength.
A turned-off diagnostic weighs by kind, scope and whether a comment says why (`WEIGHTS`); turning everything off
everywhere (`-*`, `ALL`, `-w`) leaves nothing. Allowed code suppressions (`breaches.allowed`) of bug-finding rules
weigh `DENSITY` per thousand lines of the tool's languages but test data, at most `MOST_DENSITY`; one that breaches
loses its file's lines instead (#932). Suppressing only rules that find no bugs weighs nothing. Each rule's comments
weigh below `BELOW` times turning the rule off, per file and everywhere. A file suppressed whole weighs as a one-file
blanket. Numbers: `policy/strength.toml` (upstream #440).
Rules wrong for test code, switched off only there, weigh nothing (`test_idioms`, #558).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.breaches import allowed, costs_lines
from project_validator.facts import Facts
from project_validator.facts.roles import fixture_data
from project_validator.facts.structure import SourceFile
from project_validator.facts.suppressions import BLANKET, FILE, GLOBAL, KEY, Disabled, Suppressions, finding_bugs
from project_validator.facts.tools import known_tools
from project_validator.test_idioms import TestCode

_TABLE = policy_tables.load("strength")  # its comments say why each number is what it is
# The strength a gate's strongest tool needs for the gate to count.
COVERED: float = _TABLE["covered"]
# (kind, scope, justified) -> weight.
WEIGHTS: Mapping[tuple[str, str, bool], float] = {
    (kind, scope, justified): weights["justified" if justified else "unjustified"]
    for kind, scopes in _TABLE["weights"].items()
    for scope, weights in scopes.items()
    for justified in (False, True)
}
_DENSITY: Mapping[str, float] = _TABLE["density"]
DENSITY, MOST_DENSITY, BELOW = (_DENSITY[name] for name in ("per_thousand", "most", "below"))


def _counted(facts: Facts) -> list[Disabled]:
    """What the configuration turns off, but rules wrong for test code turned off only there."""
    tests = TestCode(facts)
    return [disabled for disabled in facts.of(Disabled) if not tests.free(disabled)]


def _weights(facts: Facts) -> dict[str, float]:
    """Each tool's switch-offs, weighed, but those costing product files' lines instead (`costs_lines`), though they
    are still turned off (`turned_off`)."""
    found: dict[str, float] = {}
    for disabled in _counted(facts):
        if costs_lines(disabled, facts):
            continue
        found[disabled.tool] = (
            found.get(disabled.tool, 0.0) + WEIGHTS[disabled.kind, disabled.scope, disabled.justified]
        )
    return found


def _held(comments: int, rule: str, scope: str, thousands: float) -> float:
    """The weight of `comments` turning off `rule`, capped below turning it off, with a reason, in `scope`."""
    return min(comments * DENSITY / thousands, BELOW * WEIGHTS[BLANKET if rule == "*" else KEY, scope, True])


def _comments(facts: Facts) -> dict[tuple[str, str], dict[str, int]]:
    """Per (tool, bug-finding rule) the code's allowed comments turn off: how many in each file."""
    found: dict[tuple[str, str], dict[str, int]] = {}
    tests = TestCode(facts)
    for suppressions in facts.of(Suppressions):
        for each in allowed(suppressions, facts):
            tool = suppressions.silenced(each)
            rules = tests.counted(tool, suppressions.origin.path, each.rules)
            if each.rules and not rules:
                continue
            for rule in finding_bugs(tool, rules):
                files = found.setdefault((tool, rule), {})
                files[suppressions.origin.path] = files.get(suppressions.origin.path, 0) + 1
    return found


def _densities(facts: Facts) -> dict[str, float]:
    """Each tool's code suppressions, weighed by density in the lines of its languages' code they are read in: all but
    test data (`suppression_facts`, #712)."""
    languages = {tool.name: tool.languages for tool in known_tools()}
    sources = [source for source in facts.of(SourceFile) if not fixture_data(source.path)]

    def thousands(tool: str) -> float:
        lines = sum(source.lines for source in sources if source.language in languages.get(tool, frozenset()))
        # No lines of its own (the compiler): any floor puts each comment past its cap.
        return max(lines, 1) / 1000  # pragma: no mutate

    weighed: dict[str, float] = {}
    for (tool, rule), files in _comments(facts).items():
        in_files = sum(_held(comments, rule, FILE, thousands(tool)) for comments in files.values())
        everywhere = BELOW * WEIGHTS[BLANKET if rule == "*" else KEY, GLOBAL, True]
        weighed[tool] = weighed.get(tool, 0.0) + min(in_files, everywhere)
    densities = {tool: min(MOST_DENSITY, weight) for tool, weight in weighed.items()}
    for suppressions in facts.of(Suppressions):
        if suppressions.blanket:
            tool = suppressions.tool
            # A file turned off whole weighs the same with a reason or without (policy/strength.toml).
            whole = WEIGHTS[BLANKET, FILE, False]  # pragma: no mutate
            densities[tool] = densities.get(tool, 0.0) + whole
    return densities


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnedOff:
    """A bug-finding diagnostic turned off for `tool` in `path`; its weight is what re-enabling it restores."""

    tool: str
    diagnostic: str
    path: str
    weight: float
    why: str = ""  # what the diagnostic guards against, if known


def turned_off(facts: Facts) -> tuple[TurnedOff, ...]:
    """Bug-finding diagnostics the tools' configuration turns off (blanket or key), heaviest first."""
    found = (
        TurnedOff(
            tool=disabled.tool,
            diagnostic=disabled.diagnostic,
            path=disabled.origin.path,
            weight=WEIGHTS[disabled.kind, disabled.scope, disabled.justified],
            why=disabled.why,
        )
        for disabled in _counted(facts)
        if disabled.kind in (BLANKET, KEY)
    )
    return tuple(sorted(found, key=lambda off: -off.weight))


def causes(facts: Facts) -> dict[str, tuple[float, float]]:
    """Per weakened tool: (strength its configuration takes, strength code comments take)."""
    weights, densities = _weights(facts), _densities(facts)
    return {tool: (weights.get(tool, 0.0), densities.get(tool, 0.0)) for tool in {*weights, *densities}}


def strengths(facts: Facts) -> dict[str, float]:
    """The strength of each weakened tool; others are at full strength, 1."""
    return {
        tool: round(max(0.0, 1.0 - configuration - comments), 6)
        for tool, (configuration, comments) in causes(facts).items()
    }


__all__ = [
    "BELOW",
    "COVERED",
    "DENSITY",
    "MOST_DENSITY",
    "WEIGHTS",
    "TurnedOff",
    "causes",
    "strengths",
    "turned_off",
]
