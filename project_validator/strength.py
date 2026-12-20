"""A tool's strength (upstream #295): how much of it is left on, 0 to 1, after configuration and code suppressions.

    strength = max(0, 1 - weights of what the configuration turns off - density of suppressions in the code)

A slot fills as far as its strongest tool is strong; the gate is in place only at `COVERED` or above. Its extra credit
scales with strength.
A turned-off diagnostic weighs by kind, scope and whether a comment says why (`WEIGHTS`); turning everything off
everywhere (`-*`, `ALL`, `-w`) leaves nothing. Code suppressions of bug-finding rules weigh `DENSITY` per thousand
product lines of the tool's languages (`JUSTIFIED_DENSITY` if justified), at most `MOST_DENSITY`; suppressing only
rules that find no bugs weighs nothing. Each rule's comments weigh below `BELOW` times turning the rule off, per file
and everywhere. A file suppressed whole weighs as a one-file blanket. Numbers: `policy/strength.toml` (upstream #440).
Rules wrong for test code, switched off only there, weigh nothing (`test_idioms`, #558).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.facts import Facts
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
DENSITY, JUSTIFIED_DENSITY, MOST_DENSITY, BELOW = (
    _DENSITY[name] for name in ("unjustified", "justified", "most", "below")
)


def _counted(facts: Facts) -> list[Disabled]:
    """What the configuration turns off, but rules wrong for test code turned off only there."""
    tests = TestCode(facts)
    return [disabled for disabled in facts.of(Disabled) if not tests.free(disabled)]


def _weights(facts: Facts) -> dict[str, float]:
    found: dict[str, float] = {}
    for disabled in _counted(facts):
        found[disabled.tool] = (
            found.get(disabled.tool, 0.0) + WEIGHTS[disabled.kind, disabled.scope, disabled.justified]
        )
    return found


def _held(justified: list[bool], rule: str, scope: str, thousands: float) -> float:
    """The weight of comments turning off `rule`, capped below turning it off in `scope`."""
    weighed = sum(JUSTIFIED_DENSITY if each else DENSITY for each in justified) / thousands
    return min(weighed, BELOW * WEIGHTS[BLANKET if rule == "*" else KEY, scope, all(justified)])


def _comments(facts: Facts) -> dict[tuple[str, str], dict[str, list[bool]]]:
    """Per (tool, bug-finding rule) the code's comments turn off: per file, whether each comment is justified."""
    found: dict[tuple[str, str], dict[str, list[bool]]] = {}
    tests = TestCode(facts)
    for suppressions in facts.of(Suppressions):
        for each in suppressions.found:
            rules = tests.counted(suppressions.tool, suppressions.origin.path, each.rules)
            if each.rules and not rules:
                continue
            for rule in finding_bugs(suppressions.tool, rules):
                files = found.setdefault((suppressions.tool, rule), {})
                files.setdefault(suppressions.origin.path, []).append(each.justified)
    return found


def _densities(facts: Facts) -> dict[str, float]:
    """Each tool's code suppressions, weighed by density in its languages' product lines."""
    languages = {tool.name: tool.languages for tool in known_tools()}
    sources = [source for source in facts.of(SourceFile) if source.role == "product"]

    def thousands(tool: str) -> float:
        lines = sum(source.lines for source in sources if source.language in languages.get(tool, frozenset()))
        return max(lines, 1) / 1000

    weighed: dict[str, float] = {}
    for (tool, rule), files in _comments(facts).items():
        in_files = sum(_held(justified, rule, FILE, thousands(tool)) for justified in files.values())
        everywhere = BELOW * WEIGHTS[BLANKET if rule == "*" else KEY, GLOBAL, all(map(all, files.values()))]
        weighed[tool] = weighed.get(tool, 0.0) + min(in_files, everywhere)
    densities = {tool: min(MOST_DENSITY, weight) for tool, weight in weighed.items()}
    for suppressions in facts.of(Suppressions):
        if suppressions.blanket:
            tool = suppressions.tool
            densities[tool] = densities.get(tool, 0.0) + WEIGHTS[BLANKET, FILE, False]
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
    "JUSTIFIED_DENSITY",
    "MOST_DENSITY",
    "WEIGHTS",
    "TurnedOff",
    "causes",
    "strengths",
    "turned_off",
]
