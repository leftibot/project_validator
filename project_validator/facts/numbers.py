"""Thresholds as numbers: one reading for coverage thresholds, function length limits and mutation gates (#812).

A value that is no number (`$MIN`, a bare option) is not known: it is neither credited as a gate nor taken for none.
"""

from __future__ import annotations

from collections.abc import Iterable


def number(value: object) -> float | None:
    """A threshold's value as a number (`80`, `0.8`, `90%`); None for one that is not (`$MIN`, `""`, `true`)."""
    if isinstance(value, bool):
        return None
    try:
        return float(str(value).strip().removesuffix("%"))
    except ValueError:
        return None


def not_numbers(whether: str, given: Iterable[str]) -> str:
    """Why `whether` is not known: the thresholds `given` (as given) are no numbers; "" for none."""
    found = ", ".join(given)
    return f"whether {whether}: {found}, not a number" if found else ""


__all__ = ["not_numbers", "number"]
