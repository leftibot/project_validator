"""emptyproof's public library API (#975): analyse a project once, then read its results, score and reports.

Provisional before 1.0: a minor release may change it, and then bumps the format version each JSON form carries
(`Results.version`, `Score.version`). Only `__all__` is the API; the rest, here and elsewhere, is internal. See
docs/api.md.

- `analyse` runs the whole extraction and the checks, with the CLI's options; it reads the project's
  `.emptyproof.toml` as the CLI does, and never uses the network unless `fetch=True`.
- `results`, `score` and `render` read that analysis; nothing extracts again.
- A failed extraction is not raised: `Analysis.error` holds it, and every check is UNKNOWN, as in the CLI's report.
- Not thread-safe: module-level caches and the condition registry are shared, so analyses in one process run one at
  a time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, TypedDict, Unpack

from emptyproof import __version__, gitignore, yaml_support
from emptyproof.addresses import check_id, place_id
from emptyproof.analysis import analyse as _analyse
from emptyproof.core import DEFAULT_MAX_FILE_SIZE, Context, Detail, ExtractionError, Options, Progress, Project
from emptyproof.facts.auxiliary import COMMAND_LINE_KEY, Selectors
from emptyproof.grid import render_grid, where_from
from emptyproof.named import read_named
from emptyproof.plugins import PluginError, discover
from emptyproof.runner import Report, SelectionError, select
from emptyproof.score import SCORE_VERSION
from emptyproof.views import html as html_view
from emptyproof.views import text as text_view

if TYPE_CHECKING:
    from emptyproof import analysis as internal
    from emptyproof import score as scoring

# Each JSON output's format version (upstream #337). A format change bumps its version and is noted in the changelog;
# schemas are in `emptyproof/schemas` (upstream #467).
JSON_FORMATS = {
    "results": "12",
    "facts": "2",
    "answers": "2",
    "map": "1",
    "checks": "1",
    "support-matrix": "1",
    "project-reports": "1",
}

type Format = Literal["text", "markdown", "json", "html"]
FORMATS: tuple[Format, ...] = ("text", "markdown", "json", "html")


class UsageError(ValueError):
    """An option `analyse` cannot use: an unknown check, a missing plugin, a refused `.emptyproof.toml`, a path that
    is not a directory, or a dependency emptyproof needs that is not installed."""


@dataclass(frozen=True, slots=True)
class Analysis:
    """One analysis of a project, from `analyse`; read it with `results`, `score` and `render`."""

    path: Path
    # The emptyproof version that ran it.
    version: str
    # Set when extraction failed: every check is then UNKNOWN, and there is no score.
    error: ExtractionError | None
    _found: internal.Analysis


@dataclass(frozen=True, slots=True)
class Place:
    """A check's result for one ecosystem in one unit, as `--format json` gives it."""

    id: str
    ecosystem: str
    unit: str
    status: str
    message: str
    details: tuple[Mapping[str, object], ...]
    tools: tuple[str, ...]
    auxiliary: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "ecosystem": self.ecosystem,
            "unit": self.unit,
            "status": self.status,
            "message": self.message,
            "details": [dict(detail) for detail in self.details],
            "tools": list(self.tools),
            "auxiliary": list(self.auxiliary),
        }


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One check's result: its status (PASS, WARN, FAIL, UNKNOWN or SKIP), message, details and places."""

    id: str
    check: str
    status: str
    message: str
    details: tuple[Mapping[str, object], ...]
    places: tuple[Place, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "check": self.check,
            "status": self.status,
            "message": self.message,
            "details": [dict(detail) for detail in self.details],
            "places": [place.as_dict() for place in self.places],
        }


@dataclass(frozen=True, slots=True)
class Results:
    """Every check's result, with the unjudged `about` details and the notes; `as_dict()` is `--format json`
    without the score."""

    version: str
    checks: tuple[CheckResult, ...]
    about: tuple[Mapping[str, object], ...]
    notes: tuple[Mapping[str, object], ...]

    def as_dict(self) -> dict[str, object]:
        return versioned(
            "results",
            [found.as_dict() for found in self.checks],
            about=[dict(detail) for detail in self.about],
            notes=[dict(note) for note in self.notes],
        )


@dataclass(frozen=True, slots=True)
class Score:
    """The score: `percent` of the slots filled, whether every check could be judged, and the `--format json` score
    section as `as_dict()`."""

    version: str
    percent: float
    complete: bool
    summary: str
    _score: scoring.Score

    def as_dict(self) -> dict[str, object]:
        return self._score.as_dict()


class AnalyseOptions(TypedDict, total=False):
    """`analyse`'s options, each the CLI flag of the same name; all optional."""

    exclude: Sequence[str]
    auxiliary: Sequence[str]
    primary: Sequence[str]
    only: Sequence[str]
    skip: Sequence[str]
    plugin_dirs: Sequence[str | os.PathLike[str]]
    allow_unknown: bool
    allow_official_tags: bool
    max_file_size: int
    local_checks: str | None
    # Without it, the network is never used.
    fetch: bool
    # False: no score (`score` gives None).
    scored: bool
    # Sent each stage and check as it starts and ends.
    progress: Callable[[Progress], None] | None


def analyse(path: str | os.PathLike[str], **options: Unpack[AnalyseOptions]) -> Analysis:
    """Analyse the project at `path`, as `emptyproof` does with the same options; `UsageError` for options it cannot
    use."""
    only, skip = list(options.get("only", ())), list(options.get("skip", ()))
    try:
        plugins = discover(Path(directory) for directory in options.get("plugin_dirs", ()))
        selected = select(plugins.checks, only, skip)
        project = project_of(Path(path), options)
    except (PluginError, SelectionError, ValueError) as error:
        raise UsageError(str(error)) from error
    usable(Path(path), options)
    context = Context(project, plugins.providers, options_of(options))
    found = _analyse(context, selected, scored=options.get("scored", True), progress=options.get("progress"))
    return wrapped(selection_recorded(found, {"--only": only, "--skip": skip}))


def project_of(path: Path, options: AnalyseOptions) -> Project:
    """The project at `path` with the options' code lists and its `.emptyproof.toml`; ValueError for lists or a file
    it cannot use. Shared with the CLI, which asks this before `--list`, and `usable` after."""
    root = path.resolve()
    auxiliary, primary = list(options.get("auxiliary", ())), list(options.get("primary", ()))
    if primary and auxiliary:
        raise ValueError("--primary and --auxiliary cannot be given together")
    Selectors.parse(auxiliary, primary=primary)
    excluded = frozenset(PurePosixPath(path) for path in options.get("exclude", ()))
    return Project(root, excluded, tuple(auxiliary), primary=tuple(primary), named=read_named(root))


def usable(path: Path, options: AnalyseOptions) -> None:
    """`UsageError` when a dependency emptyproof needs is not installed, `path` is not a directory, or the local
    checks script is not in it. Shared with the CLI."""
    for required in (yaml_support, gitignore):
        if not required.available():
            raise UsageError(required.MISSING_MESSAGE)
    if not path.is_dir():
        raise UsageError(f"{path} is not a directory")
    local_checks = options.get("local_checks")
    if local_checks is not None and not (path / local_checks).is_file():
        raise UsageError(f"--local-checks {local_checks} is not a file of the project")


def options_of(options: AnalyseOptions) -> Options:
    """The extraction options, with the CLI's defaults. Shared with the CLI."""
    return Options(
        max_file_size=options.get("max_file_size", DEFAULT_MAX_FILE_SIZE),
        allow_official_tags=options.get("allow_official_tags", False),
        allow_unknown=options.get("allow_unknown", False),
        local_checks=options.get("local_checks"),
        fetch=options.get("fetch", False),
    )


def wrapped(found: internal.Analysis) -> Analysis:
    """The public handle on an internal analysis (the CLI's, or `analyse`'s)."""
    return Analysis(path=found.project, version=__version__, error=found.error, _found=found)


def selection_recorded(found: internal.Analysis, given: Mapping[str, list[str]]) -> internal.Analysis:
    """`found` with the non-empty check lists `given` among the score's command-line lists, so a report names them
    and `--compare` refuses a run that judged other checks or tiers (#935)."""
    return replace(found, score=selection_recorded_score(found.score, given))


def selection_recorded_score(scored: scoring.Score | None, given: Mapping[str, list[str]]) -> scoring.Score | None:
    """`scored` with the non-empty lists `given` among its command-line lists (see `selection_recorded`)."""
    given = {option: names for option, names in given.items() if names}
    if scored is None or not given:
        return scored
    listed = scored.scope.get(COMMAND_LINE_KEY)
    lists = {**(listed if isinstance(listed, Mapping) else {}), **given}
    return replace(scored, scope={**scored.scope, COMMAND_LINE_KEY: lists})


def results(analysis: Analysis) -> Results:
    """Every check's result, as `--format json` has them."""
    found = analysis._found
    return Results(
        version=JSON_FORMATS["results"],
        checks=tuple(_check_result(report) for report in found.reports),
        about=tuple(detail.as_dict() for detail in found.about),
        notes=tuple(note.as_dict() for note in found.notes),
    )


def score(analysis: Analysis) -> Score | None:
    """The score; None when the analysis was not scored or extraction failed."""
    scored = analysis._found.score
    if scored is None:
        return None
    return Score(
        version=SCORE_VERSION,
        percent=scored.percent,
        complete=scored.complete,
        summary=scored.summary(),
        _score=scored,
    )


def render(analysis: Analysis, format: Format = "text", *, scored: bool = False) -> str:
    """The report as `emptyproof --format FORMAT` prints it (plain text, without colour); with the score when
    `scored` is true, as `--score` gives it."""
    found = analysis._found
    if format == "json":
        return json.dumps(results_json(found, scored=scored), indent=2) + "\n"
    if format == "html":
        return html_view.render(found)
    if format == "markdown":
        return markdown(found, scored=scored)
    if format == "text":
        return text_view.render(found, scored=scored) + "\n"
    raise UsageError(f"unknown format {format!r}: one of {', '.join(FORMATS)}")


def versioned(kind: str, payload: object, **beside: object) -> dict[str, object]:
    """A JSON output tagged with its format and version, the payload under the format's name."""
    return {"format": kind, "version": JSON_FORMATS[kind], kind: payload, **beside}


def report_dicts(reports: Sequence[Report]) -> list[dict[str, object]]:
    """The reports as `--format json` prints them: each check's result and its places, with ids and detail
    locations (`core.Detail`)."""
    return [_check_result(report).as_dict() for report in reports]


def results_json(found: internal.Analysis, *, scored: bool, **beside: object) -> dict[str, object]:
    """`--format json`: results, unjudged `about` details, the notes, then the score when asked for and `beside`."""
    shown = results(wrapped(found)).as_dict()
    if scored and found.score is not None:
        shown["score"] = found.score.as_dict()
    return {**shown, **beside}


def markdown(found: internal.Analysis, *, scored: bool) -> str:
    """`--format markdown`: the optional score, the results grid, unjudged details, then the notes."""
    where = where_from(os.environ, found.git)
    shown = render_grid(list(found.reports), scored=found.score if scored else None, where=where)
    for lines in (text_view.about_lines(found), text_view.notes_lines(found)):
        if lines:
            listed = (f"- {line.strip().removeprefix('- ')}" for line in lines[1:])
            shown += "\n" + "\n".join([f"**{lines[0].removesuffix(':')}**", "", *listed]) + "\n"
    return shown


def _check_result(report: Report) -> CheckResult:
    result = report.result
    return CheckResult(
        id=check_id(report.check.name),
        check=report.check.name,
        status=str(result.status),
        message=result.message,
        details=_details(result.details),
        places=tuple(
            Place(
                id=place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary)),
                ecosystem=place.ecosystem,
                unit=place.unit,
                status=str(place.result.status),
                message=place.result.message,
                details=_details(place.result.details),
                tools=tuple(place.tools),
                auxiliary=tuple(place.auxiliary),
            )
            for place in result.places
        ),
    )


def _details(details: Sequence[str]) -> tuple[Mapping[str, object], ...]:
    return tuple(Detail.of(detail).as_dict() for detail in details)


__all__ = [
    "FORMATS",
    "AnalyseOptions",
    "Analysis",
    "CheckResult",
    "ExtractionError",
    "Format",
    "Place",
    "Progress",
    "Results",
    "Score",
    "UsageError",
    "analyse",
    "render",
    "results",
    "score",
]
