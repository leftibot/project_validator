"""How much of a language's product code a gate's tool runs reach, weighed by lines (upstream #333).

A run reaches the paths its command names, or its whole scope when it names none. Tests, vendored code, build files
written in a language (Package.swift), tools' configuration and outside generators' output do not count; named
auxiliary code counts only for an answer about it (docs/rules.md section 3, #714). Code
only runs with unknown files (`ruff check $CHANGED_FILES`) could reach has unknown reach. A check may skip some kinds of
files (`policy/skipped_files.toml`): told which check asks, the selection leaves them out for that check only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from itertools import chain
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.ecosystems import formats
from project_validator.facts import Facts
from project_validator.facts.analysis import ANALYSIS, TYPE_CHECK
from project_validator.facts.auxiliary import code_label, selectors
from project_validator.facts.formatting import FORMAT
from project_validator.facts.paths import directory_of
from project_validator.facts.skipped import SkippableFile
from project_validator.facts.structure import BuildFile, SourceFile, Unit
from project_validator.facts.tools import ToolRun, owner

# Aspects a run provides for the files it is given.
PATHED = frozenset({FORMAT, ANALYSIS, TYPE_CHECK})


@dataclass(frozen=True, slots=True, kw_only=True)
class Reach:
    """The share of a unit's product lines in a language that runs reach, and the folders or files they miss, with
    lines. `unread`: places only runs with unknown files could reach (counted as reached); `reasons`: why unknown."""

    share: float
    lines: int
    missed: tuple[tuple[str, int], ...]
    unread: tuple[tuple[str, int], ...] = ()
    reasons: tuple[str, ...] = ()


# Roles that are not product code (docs/rules.md section 3): tests and vendored code; templates' reach is #811.
_NOT_PRODUCT = frozenset({"test", "vendored", "template"})

# Tools' configuration written in the language (vitest.config.ts, .prettierrc.cjs): not product code.
_CONFIGURATION = ("*.config.*", ".*")


def _configuration(path: str) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatchcase(name, pattern) for pattern in _CONFIGURATION)


def _place(path: str, unit: str) -> str:
    """Where a missed file is: its top folder below its unit, or the file itself."""
    relative = PurePosixPath(path).relative_to(unit) if unit != "." else PurePosixPath(path)
    top = relative.parts[0]
    return (
        str(PurePosixPath(unit) / top) + ("/" if len(relative.parts) > 1 else "")
        if unit != "."
        else top + ("/" if len(relative.parts) > 1 else "")
    )


_SKIPPED = policy_tables.load("skipped_files")


def skipped_kind(path: str, facts: Facts) -> str:
    """The kind of file `path` is among those some check skips (`policy/skipped_files.toml`), by its name or as an
    ecosystem found it (`SkippableFile`), or ""."""
    name = PurePosixPath(path).name
    named = (
        kind
        for kind, found in _SKIPPED["kinds"].items()
        if any(fnmatchcase(name, each) for each in found.get("names", ()))
    )
    found = (skippable.kind for skippable in facts.of(SkippableFile) if skippable.origin.path == path)
    return next(chain(named, found), "")


def skipped_why(kind: str) -> str:
    """Why a check skips files of `kind`."""
    return str(_SKIPPED["kinds"][kind]["why"])


def skips(check: str | None) -> frozenset[str]:
    """The kinds of files `check` skips; none for None (no check asking) and the checks the table does not name."""
    return frozenset(_SKIPPED["checks"].get(check, ()))


def skipped_files(language: str, unit: str, facts: Facts, check: str) -> list[SourceFile]:
    """The unit's product files of `language` that `check` skips."""
    kinds = skips(check)
    return [source for source in product_files(language, unit, facts) if skipped_kind(source.path, facts) in kinds]


def product_files(
    language: str,
    unit: str | None,
    facts: Facts,
    check: str | None = None,
    auxiliary: tuple[str, ...] | None = (),
) -> list[SourceFile]:
    """The unit's product files of `language` (every unit's for None), without build files, tools' configuration or
    generated files, nor the files `check` skips (`skips`). With `auxiliary` (what named the code an answer is about),
    the files those names make auxiliary, test code among them (`TEST_CODE`); with none, none that a name does (#714);
    with None, all but tests."""
    named = selectors(facts)
    # Without units, `owner` makes the root the one.
    units = tuple(found.directory for found in facts.of(Unit))
    kinds = skips(check)
    # A format's files may be build files (CMakeLists.txt): they are its code.
    builds = {found.origin.path for found in facts.of(BuildFile)} if language not in formats() else set()
    return [
        source
        for source in facts.of(SourceFile)
        if source.language == language
        and _own(source, builds, tests=auxiliary is not None)
        and (unit is None or owner(directory_of(source.path), units) == unit)
        and not (kinds and skipped_kind(source.path, facts) in kinds)
        and selected(code_label(named, source.path, language, source.role), auxiliary)
    ]


def _own(source: SourceFile, builds: set[str], *, tests: bool) -> bool:
    """Whether `source` is the project's code to judge: not a build file, tools' configuration or an outside
    generator's output. Examples, docs, tooling and benchmarks are product (rules section 3); tests are when `tests`."""
    role = source.role not in _NOT_PRODUCT or (tests and source.role == "test")
    return role and source.path not in builds and not _configuration(source.path) and not source.generator


def selected(name: str, auxiliary: tuple[str, ...] | None) -> bool:
    """Whether code made auxiliary by `name` ("" for product code) is what an answer about `auxiliary` code covers
    (None: any code)."""
    if auxiliary is None:
        return True
    return name in auxiliary if auxiliary else not name


# How runs reach a file: by a run whose files are known, only by one whose files are not, or by none.
_REACHED, _UNREAD, _MISSED = "reached", "unread", "missed"


def reach(
    language: str,
    unit: str,
    facts: Facts,
    runs: Iterable[ToolRun],
    check: str | None = None,
    auxiliary: tuple[str, ...] = (),
) -> Reach | None:
    """What `runs` reach of `language`'s product code in `unit` (or its `auxiliary` code, see `product_files`; without
    the files `check` skips); None when they reach all of it (or it has no lines)."""
    files = product_files(language, unit, facts, check, auxiliary)
    total = sum(source.lines for source in files)
    how, reasons = _reached_files(files, tuple(runs))
    found = _by_place(files, how, unit)
    lost = sum(found[_MISSED].values())
    if not total or (not lost and not found[_UNREAD]):
        return None
    return Reach(
        share=(total - lost) / total,
        lines=total,
        missed=tuple(sorted(found[_MISSED].items())),
        unread=tuple(sorted(found[_UNREAD].items())),
        reasons=tuple(reasons),
    )


def _reached_files(files: Iterable[SourceFile], runs: tuple[ToolRun, ...]) -> tuple[dict[str, str], dict[str, None]]:
    """How `runs` reach each file (reached, unread or missed), and why an unread run's reach is unknown."""
    known = [run for run in runs if not run.unread]
    how: dict[str, str] = {}
    reasons: dict[str, None] = {}
    for source in files:
        how[source.path] = _REACHED
        if any(run.reaches(source.path) for run in known):
            continue
        guessed = [run for run in runs if run.unread and run.reaches(source.path)]
        how[source.path] = _UNREAD if guessed else _MISSED
        reasons.update(dict.fromkeys(map(unknown_reach, guessed)))
    return how, reasons


def unknown_reach(run: ToolRun) -> str:
    """Why what a run of unknown files reaches is not known."""
    return f"what {run.tool} reaches: its files are {run.unread}"


def _by_place(files: list[SourceFile], how: Mapping[str, str], unit: str) -> dict[str, dict[str, int]]:
    """The lines of `files` by `how` runs reach them, then by place: the highest folder below the unit whose files
    are all reached that way, else the file itself (upstream #750: a folder runs reach part of is not named)."""
    within: dict[str, set[str]] = {}
    for source in files:
        for folder in _above(source.path, unit):
            within.setdefault(folder, set()).add(how[source.path])
    found: dict[str, dict[str, int]] = {_REACHED: {}, _UNREAD: {}, _MISSED: {}}
    for source in files:
        same = {how[source.path]}
        place = next((f"{folder}/" for folder in _above(source.path, unit) if within[folder] == same), source.path)
        found[how[source.path]][place] = found[how[source.path]].get(place, 0) + source.lines
    return found


def _above(path: str, unit: str) -> list[str]:
    """The folders holding `path` below its unit, the highest first."""
    folders = PurePosixPath(path).relative_to(unit).parents
    return [str(PurePosixPath(unit) / folder) for folder in reversed(folders[:-1])]


@dataclass(frozen=True, slots=True, kw_only=True)
class FolderReach:
    """For the Detected view: which tools reach all, part, none or an unknown share of one folder (or file) of a
    language's product code in a unit."""

    place: str
    lines: int
    all: tuple[str, ...] = ()
    part: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    none: tuple[str, ...] = ()


def folders(language: str, unit: str, facts: Facts, runs: Iterable[ToolRun]) -> tuple[FolderReach, ...]:
    """Each folder of `language`'s product code in `unit`, most lines first, with which tools of `runs` reach it."""
    runs = tuple(runs)
    tools = tuple(dict.fromkeys(run.tool for run in runs))
    placed: dict[str, list[SourceFile]] = {}
    for source in product_files(language, unit, facts):
        placed.setdefault(_place(source.path, unit), []).append(source)
    found = []
    for place, sources in placed.items():
        kinds: dict[str, list[str]] = {"all": [], "part": [], "unknown": [], "none": []}
        for tool in tools:
            kinds[_how_far(tool, sources, runs)].append(tool)
        lines = sum(source.lines for source in sources)
        found.append(FolderReach(place=place, lines=lines, **{kind: tuple(names) for kind, names in kinds.items()}))
    return tuple(sorted(found, key=lambda folder: (-folder.lines, folder.place)))


def _how_far(tool: str, sources: list[SourceFile], runs: tuple[ToolRun, ...]) -> str:
    """How far `tool`'s runs reach `sources`: "all", "part", "unknown" (only runs of unknown reach may), or "none"."""
    own = [run for run in runs if run.tool == tool]
    reached = [any(run.reaches(source.path) for run in own if not run.unread) for source in sources]
    if all(reached):
        return "all"
    if any(reached):
        return "part"
    unread = any(run.unread and run.reaches(source.path) for run in own for source in sources)
    return "unknown" if unread else "none"


__all__ = [
    "PATHED",
    "FolderReach",
    "Reach",
    "folders",
    "product_files",
    "reach",
    "selected",
    "skipped_files",
    "skipped_kind",
    "skipped_why",
    "skips",
]
