"""A score against an earlier one (upstream #295, `--compare BEFORE.json`): losses, then gains, slot by slot.

`--no-regression` refuses any loss, so raising the score in one place cannot hide lowering it in another. A slot
regresses when it fills less, becomes unknown, stops running a tool (even an extra-credit one), or is new and unfilled.
A slot that is gone is neither: its code went with it. Different score versions are never compared."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from project_validator.core import Status
from project_validator.losses import in_points
from project_validator.score import SCORE_VERSION, Cell, Score, floor_percent, slot_dict, where


def _signed(points: float) -> str:
    """`-50`, `+2.5`, `+0`: points as a change."""
    if abs(points) < 0.005:
        return "+0"
    return f"{'-' if points < 0 else '+'}{in_points(abs(points))}"


class ComparisonError(ValueError):
    """The earlier score cannot be compared: it is not one, or of another score version."""


type _Key = tuple[str, str, str, str]


@dataclass(frozen=True, slots=True)
class _Earlier:
    """A slot as the earlier score's JSON holds it."""

    status: Status
    fill: float
    tools: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Change:
    """How one slot changed: status before (None: new) and now, points in today's score, and tools lost or gained."""

    check: str
    ecosystem: str
    unit: str
    tier: str
    before: Status | None
    after: Status
    points: float
    tools_lost: tuple[str, ...] = ()
    tools_gained: tuple[str, ...] = ()

    def describe(self) -> str:
        """`static-analysis (C++): pass → fail, -50 points; no longer runs clang-tidy`."""
        place = where(self.ecosystem, self.unit)
        before = "new" if self.before is None else self.before.value.lower()
        text = f"{self.check}{f' ({place})' if place else ''}: {before} → {self.after.value.lower()}"
        text += f", {_signed(self.points)} points"
        if self.tools_lost:
            text += f"; no longer runs {', '.join(self.tools_lost)}"
        if self.tools_gained:
            text += f"; now runs {', '.join(self.tools_gained)}"
        return text

    def as_dict(self) -> dict[str, object]:
        return {
            **slot_dict(self.check, self.ecosystem, self.unit, self.tier),
            "tier": self.tier,
            "before": None if self.before is None else str(self.before),
            "after": str(self.after),
            "points": round(self.points, 4),
            "tools_lost": list(self.tools_lost),
            "tools_gained": list(self.tools_gained),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    """The score now against an earlier one: what regressed and what gained, each heaviest first."""

    before_percent: float
    after: Score
    regressions: tuple[Change, ...]
    gains: tuple[Change, ...]

    @property
    def percent_delta(self) -> float:
        return round(self.after.percent - self.before_percent, 4)

    def lines(self, name: str, *, markdown: bool = False) -> list[str]:
        """The comparison for the text or Markdown report: the score's change, then regressions and gains."""
        head = (
            f"{floor_percent(self.before_percent)}% → {floor_percent(self.after.percent)}% "
            f"({_signed(self.percent_delta)} points)"
        )
        lines = [f"**Since `{name}`:** {head}" if markdown else f"Since {name}: {head}"]
        for title, changes in (("Regressions", self.regressions), ("Gains", self.gains)):
            if changes:
                lines.append(f"**{title}:**" if markdown else f"{title}:")
                lines.extend(f"{'-' if markdown else '  -'} {change.describe()}" for change in changes)
        return lines

    def as_dict(self) -> dict[str, object]:
        return {
            "before": {"percent": round(self.before_percent, 2)},
            "percent_delta": self.percent_delta,
            "regressions": [change.as_dict() for change in self.regressions],
            "gains": [change.as_dict() for change in self.gains],
        }


def earlier(path: Path) -> Mapping[str, object]:
    """The score in an earlier run's JSON (`--format json --score`), or in a file of its own."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ComparisonError(f"{path} cannot be read as JSON: {error}") from error
    found = document.get("score", document) if isinstance(document, dict) else None
    if not isinstance(found, dict) or not isinstance(found.get("cells"), list):
        raise ComparisonError(f"{path} holds no score: write it with --format json --score")
    return found


def check_version(before: Mapping[str, object]) -> None:
    """Raise unless the earlier score has this score version."""
    if before.get("version") != SCORE_VERSION:
        raise ComparisonError(
            f"the earlier score is score version {before.get('version')}, not {SCORE_VERSION}: numbers of different "
            "versions are not compared"
        )


def compare(before: Mapping[str, object], after: Score) -> Comparison:
    """The score `after` against the score `before` holds (see `earlier`)."""
    check_version(before)
    if _paths(before.get("scope")) != _paths(after.scope):
        raise ComparisonError(
            "the two runs judged different code (the score's scope: the repository file's entries and the lists "
            "given on the command line): their numbers are not compared"
        )
    slots = _earlier_slots(before.get("cells"))
    changes = [change for cell in after.cells if (change := _change(cell, slots.get(_key(cell)), after.slots))]
    regressions = [change for change in changes if _regressed(change, slots.get(_key_of(change)))]
    gains = [change for change in changes if change not in regressions]
    return Comparison(
        before_percent=_float(before.get("percent")),
        after=after,
        regressions=tuple(sorted(regressions, key=lambda change: change.points)),
        gains=tuple(sorted(gains, key=lambda change: -change.points)),
    )


def _paths(scope: object) -> dict[str, list[str]]:
    """A score's scope without the reasons, which can change without changing what is judged."""
    found = scope if isinstance(scope, Mapping) else {}
    return {key: sorted(_entries(value)) for key, value in found.items()}


def _entries(listed: object) -> list[str]:
    """`tools/gen` for a path -> reason entry; `--auxiliary scripts/` for an option -> names entry."""
    found: list[str] = []
    for key, value in listed.items() if isinstance(listed, Mapping) else ():
        found += [f"{key} {name}" for name in value] if isinstance(value, list) else [str(key)]
    return found


def _key(cell: Cell) -> _Key:
    return cell.check, cell.ecosystem, cell.unit, cell.tier


def _key_of(change: Change) -> _Key:
    return change.check, change.ecosystem, change.unit, change.tier


def _float(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _earlier_slots(cells: object) -> dict[_Key, _Earlier]:
    found: dict[_Key, _Earlier] = {}
    for cell in cells if isinstance(cells, Sequence) else ():
        if not isinstance(cell, Mapping):
            continue
        key = tuple(str(cell.get(name, "")) for name in ("check", "ecosystem", "unit", "tier"))
        weight = _float(cell.get("weight"))
        tools = cell.get("tools")
        found[(key[0], key[1], key[2], key[3])] = _Earlier(
            status=Status(cell.get("status", "UNKNOWN")),
            fill=_float(cell.get("filled")) / weight if weight else 0.0,
            tools=tuple(str(tool) for tool in tools) if isinstance(tools, list) else (),
        )
    return found


def _change(cell: Cell, before: _Earlier | None, slots: float) -> Change | None:
    """How `cell` changed from `before` (None: new), or None if unchanged.

    Points are the change in fill at today's weight; extra credit is not counted, but a lost tool is still a change.
    """
    fill = cell.fill
    was = before or _Earlier(status=cell.status, fill=1.0, tools=cell.tools)
    points = (fill - was.fill) * cell.weight * 100.0 / slots if slots else 0.0
    lost = tuple(tool for tool in was.tools if tool not in cell.tools)
    gained = tuple(tool for tool in cell.tools if tool not in was.tools)
    if before is not None and abs(points) < 1e-9 and was.status is cell.status and not lost and not gained:
        return None
    if before is None and fill >= 1.0:
        return None  # a new, filled slot: nothing lost
    return Change(
        check=cell.check,
        ecosystem=cell.ecosystem,
        unit=cell.unit,
        tier=cell.tier,
        before=None if before is None else before.status,
        after=cell.status,
        points=points,
        tools_lost=lost,
        tools_gained=gained,
    )


def _regressed(change: Change, before: _Earlier | None) -> bool:
    """Whether the change is a loss: new and unfilled, less filled, now unknown, or a tool gone."""
    if before is None:
        return True
    became_unknown = change.after is Status.UNKNOWN and change.before is not Status.UNKNOWN
    rounding = -1e-9
    # At exactly the rounding, either side is rounding.
    lost = change.points < rounding  # pragma: no mutate
    return lost or became_unknown or bool(change.tools_lost)


__all__ = ["Change", "Comparison", "ComparisonError", "check_version", "compare", "earlier"]
