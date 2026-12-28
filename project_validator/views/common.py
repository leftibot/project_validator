"""What the views share, as plain data and text: place names, check groups, and what was detected.

Keeping it here makes every view say the same thing, and lets the tests read it.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from project_validator.analysis import Analysis, Git, RoleSummary
from project_validator.core import Placed, Status
from project_validator.ecosystems import registered
from project_validator.explanations import CATEGORIES, category
from project_validator.facts import Facts, PartlyRead
from project_validator.facts.auxiliary import auxiliary_label
from project_validator.facts.roles import ROLE_NAMES
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.tools import ToolRun
from project_validator.project_map import LanguageFiles, Place
from project_validator.questions import runs_of
from project_validator.questions.reach import PATHED, FolderReach, folders
from project_validator.runner import Report
from project_validator.score import Score, where
from project_validator.words import counted, folder, thousands

# How each status is shown, in words and as a symbol, worst first.
STATUS_ORDER = tuple(sorted(Status, key=lambda status: -status.severity))
SYMBOLS = {Status.PASS: "✔", Status.WARN: "▲", Status.FAIL: "✘", Status.UNKNOWN: "?", Status.SKIP: "-"}
OUTCOMES = {
    Status.PASS: "passed",
    Status.WARN: "warned",
    Status.FAIL: "failed",
    Status.UNKNOWN: "unknown",
    Status.SKIP: "skipped",
}


def branch_label(git: Git) -> str:
    """The branch a checkout is on, or "detached"."""
    return git.branch if git.branch not in (None, "HEAD") else "detached"


def credit(value: float) -> str:
    """Extra credit, in percent, as the views show it: a tenth below one point, whole points above."""
    return f"{value:.1f}" if value < 1 else str(math.floor(round(value, 6)))


def dedupe(lines: Iterable[str]) -> list[str]:
    """`lines` without repeats, in order."""
    return list(dict.fromkeys(lines))


def place_label(place: Placed) -> str:
    """`C++`, `C++ in lib`, `Python (tests only)`, `Python (auxiliary: tooling)`; "" for the whole project."""
    unit = "" if place.unit in ("", ".") else f" in {place.unit}"
    auxiliary = f" ({auxiliary_label(place.auxiliary)})" if place.auxiliary else ""
    return f"{place.ecosystem}{unit}{auxiliary}"


# A row of the score's breakdown: (name, percent, filled, slots).
ScoreRow = tuple[str, float, float, float]


def _part_name(name: str) -> str:
    return {"": "the whole project", ".": ". (the root)"}.get(name, name)


def score_parts(scored: Score) -> list[tuple[str, list[ScoreRow]]]:
    """The score by language, and by unit when there are several (upstream #295); rows sorted by name."""
    parts = [("language", scored.breakdown())]
    if scored.several_units:
        parts.append(("unit", scored.units()))
    return [
        (
            heading,
            [
                (_part_name(name), 100.0 * filled / slots if slots else 100.0, filled, slots)
                for name, (filled, slots) in sorted(found.items())
            ],
        )
        for heading, found in parts
    ]


def judged_places(report: Report) -> list[Placed]:
    """The places a report judged (not skipped), worst first."""
    places = [place for place in report.result.places if place.result.status is not Status.SKIP]
    return sorted(places, key=lambda place: STATUS_ORDER.index(place.result.status))


def is_skipped(report: Report) -> bool:
    return report.result.status is Status.SKIP


@dataclass(frozen=True, slots=True)
class Group:
    category: str
    reports: tuple[Report, ...]

    @property
    def counts(self) -> Counter[Status]:
        return Counter(report.result.status for report in self.reports)


def grouped(reports: Sequence[Report]) -> list[Group]:
    """The judged reports by category, in the categories' order, worst first within each."""
    order = (*CATEGORIES, "Other")
    by_category: dict[str, list[Report]] = {}
    for report in reports:
        if not is_skipped(report):
            by_category.setdefault(category(report.check.name), []).append(report)
    return [
        Group(name, tuple(sorted(by_category[name], key=lambda r: (STATUS_ORDER.index(r.result.status), r.check.name))))
        for name in order
        if name in by_category
    ]


def counts(reports: Iterable[Report]) -> Counter[Status]:
    return Counter(report.result.status for report in reports)


def summary(reports: Sequence[Report]) -> str:
    """`49 checks: 30 passed, 8 warned, 3 failed, 8 skipped`."""
    found = counts(reports)
    outcomes = ", ".join(f"{found[status]} {OUTCOMES[status]}" for status in OUTCOMES if found[status])
    return f"{counted(len(reports), 'check')}: {outcomes}" if reports else "no checks were run"


# What the text views say after the summary: how to read on (upstream #549).
HOW_TO_READ_ON = "One check in full: `--only <check> -v`; what a check means: `--explain <check>`"


def ecosystems(analysis: Analysis) -> list[tuple[str, str]]:
    """(ecosystem, what recognised it) for each ecosystem detected."""
    if analysis.structure is None:
        return []
    return [(label, ", ".join(signals)) for label, signals in analysis.structure.recognised_by.items()]


def units(analysis: Analysis) -> list[tuple[str, str, str, str]]:
    """(directory, role, build systems, languages and formats) for each unit."""
    if analysis.structure is None:
        return []
    return [
        (
            unit.directory,
            unit.role,
            ", ".join(unit.build_systems) or "none",
            ", ".join(sorted(unit.languages | unit.formats)) or "-",
        )
        for unit in analysis.structure.units
    ]


def role_line(summary_: RoleSummary) -> str:
    """`tests: tests/ (12 files, C++, Python)`, with how it is judged."""
    languages = f", {', '.join(summary_.languages)}" if summary_.languages else ""
    files = counted(summary_.files, "file")
    return f"{ROLE_NAMES.get(summary_.role, summary_.role)}: {role_directories(summary_)} ({files}{languages})"


def role_directories(summary_: RoleSummary) -> str:
    """`src/, tools/`: the top-level folders the code in a role is in."""
    return ", ".join(folder(directory) for directory in summary_.directories)


def role_judgement(summary_: RoleSummary) -> str:
    """How the code in a role is judged, and how to change it."""
    if summary_.role == "vendored":
        return "other projects' code: never judged"
    if summary_.auxiliary:
        return f"judged as auxiliary code ({summary_.named})"
    if summary_.kept and not summary_.suggestion:
        return "judged as the product: named auxiliary, but the failsafe keeps it product (see Named code)"
    judged, rest = "judged as the product", "it"
    if summary_.part:
        judged += " but for " + ", ".join(f'"{name}"' for name in summary_.part)
        judged, rest = f"{judged} ({summary_.named})", "the rest"
    return f"{judged}; {summary_.suggestion} would judge {rest} as auxiliary" if summary_.suggestion else judged


def ci_summary(analysis: Analysis) -> str:
    """`GitHub Actions: 33 jobs in 6 files`, or "none found"; then any defunct CI, which is not judged
    (`; left out as defunct: Travis CI (.travis.yml)`)."""
    structure = analysis.structure
    if structure is None or not (structure.ci_files or structure.ci_defunct):
        return "none found"
    live = "none live"
    if structure.ci_files:
        providers = ", ".join(structure.ci_providers)
        live = f"{providers}: {counted(len(structure.ci_jobs), 'job')} in {counted(len(structure.ci_files), 'file')}"
    return f"{live}; left out as defunct: {', '.join(structure.ci_defunct)}" if structure.ci_defunct else live


ABOUT_TITLE = "About the project"
ABOUT_NOTE = "shown, never judged"
# What changes no status and no score, at the end of each report (#686).
NOTES_TITLE = "Notes"


def about_rows(analysis: Analysis) -> list[tuple[str, str]]:
    """(label, text) for what is shown of the project but not judged (upstream #412), e.g. `Versions (Python)`,
    `supports >=3.10 (pyproject.toml)`."""
    return [(_about_label(detail.group, detail.subject), detail.text) for detail in analysis.about]


def _about_label(group: str, subject: str) -> str:
    """`Size (C)`; the group alone when the subject only repeats it (`CI`, not `CI (the CI)`)."""
    return group if subject.lower() in (group.lower(), f"the {group.lower()}") else f"{group} ({subject})"


def reading(analysis: Analysis) -> str:
    """`1,500 facts`, plus how many git-ignored paths were left out and how many places were read in part; no timings,
    so two runs of one commit print the same (#613)."""
    found = [thousands(len(analysis.facts.all), "fact")]
    if count := len(analysis.ignored):
        found.append(f"{counted(count, 'path')} git ignores left out")
    if count := len(partly_read(analysis)):
        found.append(f"{counted(count, 'place')} read only in part")
    return "; ".join(found)


def partly_read(analysis: Analysis) -> list[str]:
    """The places read only in part, as `subject: reason (origin)`: noted, not judged."""
    return list(
        dict.fromkeys(f"{fact.subject}: {fact.reason} ({fact.origin})" for fact in analysis.facts.of(PartlyRead))
    )


PLACES_SHOWN = 4  # folders listed for a language before the rest are counted


def place_count(place: Place) -> str:
    """`(3)`, `(1, test)`: how many of a language's files a folder holds, and their role when not the product's."""
    return f"({place.files}{'' if place.role == 'product' else f', {place.role}'})"


def shown_places(found: LanguageFiles) -> tuple[tuple[Place, ...], str]:
    """The folders of a language listed, and what is said of the rest (` and 2 more folders (5 files)`, else "")."""
    shown, rest = found.places[:PLACES_SHOWN], found.places[PLACES_SHOWN:]
    if not rest:
        return shown, ""
    return shown, f" and {counted(len(rest), 'more folder')} ({counted(sum(place.files for place in rest), 'file')})"


def file_count(found: LanguageFiles) -> str:
    """`4 files (44%)`: how many files a language has, and its share of the project's own files."""
    share = "<1" if found.share < 0.01 else str(round(found.share * 100))
    return f"{counted(found.files, 'file')} ({share}%)"


def language_files(found: LanguageFiles) -> tuple[str, str]:
    """(`4 files (44%)`, `pkg/ (3), tests/ (1, test)`): a language's file count and share, and its folders (those
    past `PLACES_SHOWN` only counted)."""
    shown, rest = shown_places(found)
    return file_count(found), ", ".join(f"{folder(place.directory)} {place_count(place)}" for place in shown) + rest


def files_by_language(analysis: Analysis) -> list[tuple[str, str, str]]:
    """(language, file count and share, folders) for each language and format, most files first."""
    if analysis.structure is None:
        return []
    return [(found.language, *language_files(found)) for found in analysis.structure.files]


@dataclass(frozen=True, slots=True, kw_only=True)
class LanguageResult:
    """What one check says of a language in one unit: a cell of the grid of units by languages."""

    check: str
    status: Status
    message: str
    place: str
    # The unit's name as the views show it (`the root`, `tools`, `tests (tests only)`), "" for the whole project.
    unit: str = ""


def worst(statuses: Iterable[Status]) -> Status:
    """The worst of `statuses`, SKIP when there are none: a language's verdict across its units, or a unit's across
    its languages."""
    return min(statuses, key=STATUS_ORDER.index, default=Status.SKIP)


def unit_name(place: Placed) -> str:
    """`the root`, `tools`, `tests (tests only)`; "" for the whole project."""
    if place.unit == "":
        return ""
    auxiliary = f" ({auxiliary_label(place.auxiliary)})" if place.auxiliary else ""
    return f"{folder(place.unit, slash=False)}{auxiliary}"


@dataclass(frozen=True, slots=True, kw_only=True)
class UnitView:
    """One unit's view: how it is built, and what each check says of each of its languages."""

    unit: str  # "." the root, "" the whole project
    role: str
    systems: str
    results: tuple[LanguageResult, ...]  # `place` holds the language


def _unit_results(placed: list[tuple[Report, Placed]], unit: str) -> tuple[LanguageResult, ...]:
    """What each check says of each of `unit`'s languages ("": the whole project)."""
    return tuple(
        LanguageResult(
            check=str(report.check.name),
            status=place.result.status,
            message=place.result.message,
            place=place.ecosystem + (f" ({auxiliary_label(place.auxiliary)})" if place.auxiliary else ""),
            unit=unit_name(place),
        )
        for report, place in placed
        if place.unit == unit
    )


def unit_views(analysis: Analysis) -> list[UnitView]:
    """Each unit's view, the root first, then the whole project's checks when there are some."""
    if analysis.structure is None:
        return []
    placed = [(report, place) for report in analysis.reports for place in judged_places(report)]
    views = [
        UnitView(
            unit=found.directory,
            role=found.role,
            systems=", ".join(found.build_systems) or "none",
            results=_unit_results(placed, found.directory),
        )
        for found in sorted(analysis.structure.units, key=lambda found: (found.directory != ".", found.directory))
    ]
    if whole := _unit_results(placed, ""):
        views.append(UnitView(unit="", role="", systems="", results=whole))
    return views


@dataclass(frozen=True, slots=True, kw_only=True)
class LanguageView:
    """One language's or format's view (upstream #388): its files, their folders, and what each check says of it."""

    language: str
    files: str
    places: tuple[Place, ...]
    results: tuple[LanguageResult, ...]


def language_views(analysis: Analysis) -> list[LanguageView]:
    """Each language's and format's view, most files first. Checks are matched through the ecosystem's places (YAML's
    through Data's)."""
    if analysis.structure is None:
        return []
    labels = {language: ecosystem.label for ecosystem in registered() for language in ecosystem.languages}
    views = []
    for found in analysis.structure.files:
        label = labels.get(found.language, found.language)
        results = tuple(
            LanguageResult(
                check=str(report.check.name),
                status=place.result.status,
                message=place.result.message,
                place=place_label(place),
                unit=unit_name(place),
            )
            for report in analysis.reports
            for place in judged_places(report)
            if place.ecosystem == label
        )
        views.append(
            LanguageView(language=found.language, files=file_count(found), places=found.places, results=results)
        )
    return views


def _folder_reach(found: FolderReach) -> str:
    """`plugins/ (10 lines): ruff check, mypy (part), not pylint`: which tools reach a folder, and how far."""
    parts = [
        *found.all,
        *(f"{tool} (part)" for tool in found.part),
        *(f"{tool} (not known)" for tool in found.unknown),
        *(f"not {tool}" for tool in found.none),
    ]
    return f"{found.place} ({counted(found.lines, 'line')}): {', '.join(parts)}"


def reach_lines(analysis: Analysis) -> list[tuple[str, str]]:
    """(language and unit, folders) for each language a tool formats or analyses in a unit: each product folder, most
    lines first, with the tools that reach it (upstream #333)."""
    facts = analysis.facts
    units = [found.directory for found in facts.of(Unit)] or ["."]
    languages = dict.fromkeys(
        source.language for source in facts.of(SourceFile) if source.role == "product" and source.language
    )
    found = (
        (where(language, unit), _language_reach(language, unit, facts)) for unit in units for language in languages
    )
    return [(place, reached) for place, reached in found if reached]


def _language_reach(language: str, unit: str, facts: Facts) -> str:
    """The product folders of `language` in `unit` with the tools that reach each; "" when no tool does."""
    # The copies `runs_of` gives, which carry the files no target running the tool compiles, as the checks see them.
    # In the facts' order, so the view is the same on every run; by equality: a run holds a dict, so it is no key.
    chosen = [run for aspect in PATHED for run in runs_of(aspect, language, unit, facts)]
    runs = [next(copy for copy in chosen if copy == run) for run in facts.of(ToolRun) if run in chosen]
    found = folders(language, unit, facts, runs) if runs else ()
    shown, rest = found[:PLACES_SHOWN], found[PLACES_SHOWN:]
    more = f"; and {counted(len(rest), 'more folder')}" if rest else ""
    return "; ".join(_folder_reach(each) for each in shown) + more


def unrecognised(analysis: Analysis) -> str:
    """The suffixes no ecosystem recognised, most common first."""
    if analysis.structure is None or not analysis.structure.unrecognised_suffixes:
        return ""
    return ", ".join(f"{suffix} ({count})" for suffix, count in analysis.structure.unrecognised_suffixes[:8])


def fact_kinds(analysis: Analysis) -> list[tuple[str, int]]:
    """Each kind of fact found, with how many, most first."""
    found = Counter(type(fact).__name__ for fact in analysis.facts.all)
    return sorted(found.items(), key=lambda item: (-item[1], item[0]))


__all__ = [
    "HOW_TO_READ_ON",
    "NOTES_TITLE",
    "OUTCOMES",
    "PLACES_SHOWN",
    "ROLE_NAMES",
    "STATUS_ORDER",
    "SYMBOLS",
    "Group",
    "LanguageResult",
    "LanguageView",
    "UnitView",
    "branch_label",
    "ci_summary",
    "counts",
    "credit",
    "dedupe",
    "ecosystems",
    "fact_kinds",
    "file_count",
    "files_by_language",
    "grouped",
    "is_skipped",
    "judged_places",
    "language_files",
    "language_views",
    "place_count",
    "place_label",
    "reach_lines",
    "reading",
    "role_directories",
    "role_judgement",
    "role_line",
    "shown_places",
    "summary",
    "unit_name",
    "unit_views",
    "units",
    "unrecognised",
    "worst",
]
