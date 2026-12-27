"""Notes (upstream #686): every observation that changes no status and no score, in one list at the end of each
report: a check's notes (`Result.notes`), why a check or one of its places does not apply, and what the project could
also use (`about.discovery`)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from project_validator.about.detail import Detail
from project_validator.core import Detail as Located
from project_validator.core import Result, Status
from project_validator.runner import Report


@dataclass(frozen=True, slots=True, kw_only=True)
class Note:
    """One note: the check it is from ("" for the project's), the ecosystem and unit it is about when one, its text."""

    check: str = ""
    ecosystem: str = ""
    unit: str | None = None
    text: str

    @property
    def label(self) -> str:
        """`platform-matrix (C++, .)`; the check alone when the note is about no place."""
        where = ", ".join(part for part in (self.ecosystem, self.unit) if part)
        return f"{self.check} ({where})" if where else self.check

    def describe(self) -> str:
        return f"{self.label}: {self.text}" if self.label else self.text

    def as_dict(self) -> dict[str, object]:
        located = Located.of(self.text)
        return {
            "check": self.check,
            "ecosystem": self.ecosystem,
            "unit": self.unit,
            "text": str(self.text),
            "file": located.file,
            "line": located.line,
        }


def _of_result(check: str, result: Result, ecosystem: str = "", unit: str | None = None) -> Iterator[Note]:
    if result.status is Status.SKIP:
        yield Note(check=check, ecosystem=ecosystem, unit=unit, text=result.message)
    yield from (Note(check=check, ecosystem=ecosystem, unit=unit, text=note) for note in result.notes)


def _of_report(report: Report) -> Iterator[Note]:
    """A check's notes: its places' when it has places, else its own."""
    name, result = report.check.name, report.result
    if not result.places:
        yield from _of_result(name, result)
        return
    for place in result.places:
        yield from _of_result(name, place.result, place.ecosystem, place.unit)


def notes_of(reports: Iterable[Report], suggestions: Iterable[Detail] = ()) -> tuple[Note, ...]:
    """Each report's notes, in report order, then what the project could also use; once each."""
    found = [note for report in reports for note in _of_report(report)]
    found += [Note(text=f"{detail.group} ({detail.subject}): {detail.text}") for detail in suggestions]
    return tuple(dict.fromkeys(found))


__all__ = ["Note", "notes_of"]
