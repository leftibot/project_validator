"""Where a score loses its points (upstream #295): what each slot lacks, by cause, heaviest first.

Next steps say what would add points; this says what costs them (`CAUSES`), so a project knows what to correct.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from project_validator.core import CAUSES as CAUSE_ROWS
from project_validator.facts.auxiliary import COMMAND_LINE_KEY
from project_validator.named import COMMAND_LINE
from project_validator.score import Cell, Score, slot_dict, where
from project_validator.words import counted

# Each cause the ledger books: what it is, and what corrects it (`policy/causes.toml`, #931).
CAUSES: dict[str, tuple[str, str]] = {name: (cause.title, cause.fix) for name, cause in CAUSE_ROWS.items()}


@dataclass(frozen=True, slots=True, kw_only=True)
class Lost:
    """What one slot loses to a cause, in points of the percent."""

    check: str
    ecosystem: str
    unit: str
    tier: str
    points: float
    detail: str = ""

    @property
    def where(self) -> str:
        return where(self.ecosystem, self.unit)

    def describe(self) -> str:
        """`static-analysis (C++): 4.2 points; clang-tidy at 0.7: …`."""
        place = f" ({self.where})" if self.where else ""
        detail = f"; {self.detail}" if self.detail else ""
        return f"{self.check}{place}: {in_points(self.points)} points{detail}"

    def as_dict(self) -> dict[str, object]:
        return {
            **slot_dict(self.check, self.ecosystem, self.unit, self.tier),
            "points": round(self.points, 2),
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Losses:
    """The points one cause costs, and the slots that lose them, the heaviest first."""

    cause: str
    slots: tuple[Lost, ...]

    @property
    def points(self) -> float:
        return sum(lost.points for lost in self.slots)

    @property
    def title(self) -> str:
        return CAUSES[self.cause][0]

    @property
    def correct(self) -> str:
        return CAUSES[self.cause][1]

    def describe(self) -> str:
        """`Gates that fail: 25 points in 3 slots; put the gate in place in CI`."""
        slots = counted(len(self.slots), "slot")
        return f"{self.title}: {in_points(self.points)} points in {slots}; {self.correct}"

    def as_dict(self) -> dict[str, object]:
        return {
            "cause": self.cause,
            "title": self.title,
            "correct": self.correct,
            "points": round(self.points, 2),
            "slots": [lost.as_dict() for lost in self.slots],
        }


def in_points(value: float) -> str:
    """Points as reported, with fewer decimals for bigger values; a loss is never rounded to nothing."""
    if value >= 10:
        return f"{value:.0f}"
    if value >= 1:
        return f"{value:.1f}"
    return f"{value:.2f}" if value >= 0.005 else "<0.01"


def _strength(value: float) -> str:
    """A strength or cost to three significant digits, so a small cost is not rounded away."""
    return f"{value:.3g}"


def _detail(cell: Cell, cause: str, weakened: dict[str, tuple[float, float]]) -> str:
    """For a weakened tool: its strength, and how much its configuration and code comments take."""
    if cause != "turned-off" or not cell.strengths:
        return ""
    tool, strength = max(zip(cell.tools, cell.strengths, strict=True), key=lambda pair: pair[1])
    said = f"{tool} at {_strength(strength)}"
    if tool not in weakened:
        return said
    configuration, comments = weakened[tool]
    return (
        f"{said}: {_strength(configuration)} turned off in its configuration, "
        f"{_strength(comments)} by comments in the code"
    )


# The ledger's list of what decided which code was judged (`Score.scope`): it costs no points itself.
NAMED_TITLE = "Code named apart"
NAMED_NOTE = "what decided which code was judged; it costs no points itself"
_NAMED = {"auxiliary": "auxiliary", "test-data": "test data, not judged", "vendored": "vendored, not judged"}


def named_entries(scope: Mapping[str, object]) -> list[str]:
    """`auxiliary: tools (a generator run by hand)` per repository file entry, then `--auxiliary tools/: given on the
    command line, not from the repository` per option."""
    found: list[str] = []
    for key, label in _NAMED.items():
        entries = scope.get(key)
        found += [f"{label}: {path} ({reason})" for path, reason in _items(entries)]
    for option, names in _items(scope.get(COMMAND_LINE_KEY)):
        found.append(f"{option} {' '.join(map(str, names if isinstance(names, list) else ()))}: {COMMAND_LINE}")
    return found


def _items(found: object) -> list[tuple[object, object]]:
    return list(found.items()) if isinstance(found, Mapping) else []


def losses(scored: Score) -> tuple[Losses, ...]:
    """Each cause with the slots it costs in `scored`, heaviest first; empty for a full score."""
    weakened = dict(scored.weakened)
    by_cause: dict[str, list[Lost]] = {}
    for cell in scored.cells:
        for cause, slots in cell.lacks():
            if slots > 1e-9:  # pragma: no mutate (exactly 1e-9 slots is rounding either way)
                points, detail = 100.0 * slots / scored.slots, _detail(cell, cause, weakened)
                lost = Lost(
                    check=cell.check,
                    ecosystem=cell.ecosystem,
                    unit=cell.unit,
                    tier=cell.tier,
                    points=points,
                    detail=detail,
                )
                by_cause.setdefault(cause, []).append(lost)
    found = (
        Losses(cause=cause, slots=tuple(sorted(slots, key=lambda lost: (-lost.points, lost.check, lost.where))))
        for cause, slots in by_cause.items()
    )
    return tuple(sorted(found, key=lambda each: -each.points))


__all__ = ["CAUSES", "NAMED_NOTE", "NAMED_TITLE", "Losses", "Lost", "in_points", "losses", "named_entries"]
