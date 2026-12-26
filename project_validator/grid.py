"""One project's results as Markdown (`--format markdown`), for a CI job summary or a PR comment (upstream #551 M2-M4).

The optional score, a grid of checks by ecosystem and unit, the whole-project checks, then the findings folded in
`<details>`. Check names link the Checks page. Rows and columns all "—" are dropped; past `MOST_COLUMNS` columns there
is a table per unit. On GitHub Actions, file details link the file at the commit, and output past `MOST_CHARACTERS` is
summed up with a pointer to the run's HTML report.
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from project_validator.addresses import CHECKS_PAGE, check_id, checks_url, place_id
from project_validator.analysis import Git, file_url
from project_validator.core import Detail, Placed, Status
from project_validator.ecosystems import applies_to
from project_validator.facts.auxiliary import auxiliary_label
from project_validator.losses import Lost, in_points
from project_validator.runner import Report
from project_validator.score import Score, floor_percent
from project_validator.views.common import dedupe, judged_places, place_label, score_parts
from project_validator.views.text import LOST_SLOTS, NEXT_STEPS
from project_validator.words import counted, folder

MARKS: Mapping[Status, str] = {
    Status.PASS: "✅",
    Status.WARN: "⚠️",
    Status.FAIL: "❌",
    Status.UNKNOWN: "❔",
    Status.SKIP: "⏭️",
}

# (unit, ecosystem, auxiliary); a unit of "" is the whole project. A unit's auxiliary code, its tests beside the
# product say, is a column beside the product's (#714).
_Column = tuple[str, str, bool]
NONE = "—"  # a cell where the check does not apply
MOST_COLUMNS = 8  # a grid wider than this is a table per unit
MOST_CHARACTERS = 60_000  # past this, the results are summed up: GitHub takes 65,536 in a comment
_NO_BREAK = "\u2011"  # a hyphen a line never breaks at: a check's name stays whole in a narrow column


@dataclass(frozen=True, slots=True, kw_only=True)
class Where:
    """Where the Markdown can link: the project's files on the web (`git`) and the CI run holding the HTML report."""

    git: Git = field(default_factory=Git)
    run: str | None = None


def where_from(environment: Mapping[str, str], git: Git) -> Where:
    """Where a GitHub Actions run can link, from its `GITHUB_*` variables; nowhere outside one."""
    server, repository = environment.get("GITHUB_SERVER_URL"), environment.get("GITHUB_REPOSITORY")
    if not (server and repository):
        return Where()
    web = f"{server.rstrip('/')}/{repository}"
    run = environment.get("GITHUB_RUN_ID")
    return Where(
        git=Git(commit=environment.get("GITHUB_SHA") or git.commit, web=web),
        run=f"{web}/actions/runs/{run}" if run else None,
    )


_HEAD = (
    "# project_validator results",
    "",
    "✅ pass · ⚠️ warn · ❌ fail · ❔ unknown · ⏭️ skip · — does not apply",
)


def _md(text: str) -> str:
    """The text with Markdown markup characters escaped."""
    return "".join(f"\\{char}" if char in "\\`*_[]<>|~" else char for char in text)


def _check(name: str, *, whole: bool = False) -> str:
    """A check's name linked to the Checks page; `whole` keeps its hyphens from breaking (in a grid)."""
    shown = name.replace("-", _NO_BREAK) if whole else name
    return f"[`{shown}`]({checks_url(name)})"


def _detail(detail: str, git: Git) -> str:
    """A detail, linked to its file and line when it names one and the files are on the web."""
    where = Detail.of(detail).where
    url = file_url(git, where)
    return _md(detail) + (f" ([{_md(where)}]({url}))" if url else "")


def _columns(rows: Sequence[Report]) -> list[_Column]:
    places = [place for row in rows for place in row.result.places]
    units = {_column_of(place) for place in places if place.unit}
    whole = {("", place.ecosystem, False) for place in places} - {("", ecosystem, False) for _, ecosystem, _ in units}
    return sorted(units | whole, key=lambda column: (column[0] not in ("", "."), *column))


def _column_of(place: Placed) -> _Column:
    return place.unit, place.ecosystem, bool(place.auxiliary)


def _auxiliary(rows: Sequence[Report]) -> dict[_Column, tuple[str, ...]]:
    """Why each column's code is auxiliary, from any check that judged it so, for the heading to say once."""
    found: dict[_Column, dict[str, None]] = {}
    for place in (place for row in rows for place in row.result.places if place.auxiliary):
        found.setdefault(_column_of(place), {}).update(dict.fromkeys(place.auxiliary))
    return {column: tuple(names) for column, names in found.items()}


def _heading(column: _Column, single_unit: bool, auxiliary: tuple[str, ...] = ()) -> str:
    unit, ecosystem, _ = column
    where = folder(unit, slash=False)  # pragma: no mutate (slash=None reads as False)
    name = ecosystem if single_unit or not unit else f"{ecosystem} in {where}"
    return _md(f"{name} ({auxiliary_label(auxiliary)})" if auxiliary else name)


def _cell(row: Report, column: _Column) -> str:
    places = row.result.places
    if not places:
        return MARKS[row.result.status] if column[1] in applies_to(row.check) else NONE
    ecosystem = column[1]
    by_place = {_column_of(place): place for place in reversed(places)}
    found = by_place.get(column) or by_place.get(("", ecosystem, False))
    if found is None:
        return NONE
    tools = ", ".join(_md(tool) for tool in found.tools)
    return " ".join(part for part in (MARKS[found.result.status], tools) if part)


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [f"| {' | '.join(headers)} |", "|" + "---|" * len(headers)]
    return lines + [f"| {' | '.join(cells)} |" for cells in rows]


_NO_ECOSYSTEM = (
    "No ecosystem was recognised in this project: the checks of every project ran, and those of a language or format "
    "did not apply."
)


def _grid(rows: Sequence[Report], columns: Sequence[_Column], single_unit: bool) -> list[str]:
    """The grid of `rows` against `columns`, without a row or a column that is all "—"."""
    auxiliary = _auxiliary(rows)
    cells = {row.check.name: [_cell(row, column) for column in columns] for row in rows}
    kept = [index for index in range(len(columns)) if any(found[index] != NONE for found in cells.values())]
    headers = ["Check", *(_heading(columns[index], single_unit, auxiliary.get(columns[index], ())) for index in kept)]
    body = [
        [_check(row.check.name, whole=True), *(cells[row.check.name][index] for index in kept)]
        for row in rows
        if any(cells[row.check.name][index] != NONE for index in kept)
    ]
    return _table(headers, body)


def _unit_heading(unit: str) -> str:
    return "### The whole project" if not unit else f"### In {_md(folder(unit, slash=False))}"


def _grid_section(reports: Sequence[Report]) -> list[str]:
    rows = [report for report in reports if report.check.languages]
    columns = _columns(rows)
    if not columns:
        return ["## Results by ecosystem", "", _NO_ECOSYSTEM] if rows else []
    units = list(dict.fromkeys(column[0] for column in columns))
    if len(columns) <= MOST_COLUMNS or len(units) == 1:
        return ["## Results by ecosystem", "", *_grid(rows, columns, len(units) == 1)]
    lines = ["## Results by ecosystem"]
    for unit in units:
        own = [column for column in columns if column[0] == unit]
        lines += ["", _unit_heading(unit), "", *_grid(rows, own, True)]
    return lines


def _whole_project_section(reports: Sequence[Report]) -> list[str]:
    rows = [
        [_check(r.check.name, whole=True), f"{MARKS[r.result.status]} {_md(r.result.message)}"]
        for r in reports
        if not r.check.languages
    ]
    if not rows:
        return []
    return ["## Whole project", "", *_table(["Check", "Result"], rows)]


def _anchor(id_: str) -> str:
    """An anchor a link can point at (`#check-coverage`), as GitHub keeps one (see `project_validator.addresses`)."""
    return f'<a id="{id_}"></a>'


def _place_anchor(report: Report, place: Placed) -> str:
    return _anchor(place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary)))


FINDINGS = (Status.WARN, Status.FAIL, Status.UNKNOWN)  # the statuses a finding has


def _finding_body(report: Report, git: Git) -> list[str]:
    """A finding's places with their details (or just the details, for one place), and a link to what it means."""
    result = report.result
    places = judged_places(report)
    if len(places) <= 1:
        lines = [f"- {_detail(found, git)}" for found in result.details]
    else:
        lines = []
        for place in places:
            label = f"{_place_anchor(report, place)}{_md(place_label(place))}"
            lines.append(f"- {MARKS[place.result.status]} {label}: {_md(place.result.message)}")
            lines.extend(f"  - {_detail(found, git)}" for found in dedupe(place.result.details))
    return [*lines, f"- [What `{report.check.name}` means, and how to fix it]({checks_url(report.check.name)})"]


def _finding(report: Report, git: Git) -> list[str]:
    """A check's finding folded in `<details>`, with anchors for the check and each place it judged."""
    result = report.result
    places = judged_places(report)
    anchors = _anchor(check_id(report.check.name))
    if len(places) <= 1:
        anchors += "".join(_place_anchor(report, place) for place in places)
    message = f": {html.escape(result.message)}" if len(places) <= 1 else ""
    summary = f"{MARKS[result.status]} {anchors}<code>{html.escape(report.check.name)}</code>{message}"
    return [f"<details><summary>{summary}</summary>", "", *_finding_body(report, git), "", "</details>"]


def _passing(reports: Sequence[Report]) -> list[str]:
    """The checks that pass, folded into one list."""
    passed = [report for report in reports if report.result.status is Status.PASS]
    if not passed:
        return []
    names = ", ".join(_check(report.check.name) for report in passed)
    said = f"{counted(len(passed), 'check')} {'passes' if len(passed) == 1 else 'pass'}"
    return [f"<details><summary>{MARKS[Status.PASS]} {said}</summary>", "", names, "", "</details>"]


def _findings_section(reports: Sequence[Report], git: Git) -> list[str]:
    blocks = [_finding(report, git) for report in reports if report.result.status in FINDINGS]
    if not blocks:
        return []
    lines = ["## Findings"]
    for block in [*blocks, _passing(reports)]:
        lines += ["", *block] if block else []
    return lines


def _in_cell(text: str) -> str:
    """The validator's own Markdown, with `|` escaped so it stays in its table cell."""
    return text.replace("|", "\\|")


def _breakdown(scored: Score) -> list[str]:
    lines: list[str] = []
    for heading, rows in score_parts(scored):
        body = [
            [_md(name), f"{floor_percent(percent)}%", f"{round(filled, 2):g} of {round(slots, 2):g}"]
            for name, percent, filled, slots in rows
        ]
        lines += ["", f"### By {heading}", "", *_table([heading.capitalize(), "Gates in place", "Slots filled"], body)]
    return lines


def _next_steps(scored: Score) -> list[str]:
    if not scored.next_steps:
        return []
    body = [
        [
            f"+{step.points:.1f}",
            f"{_anchor(step.id)}{_check(step.check) if step.check else _md(step.gate)}",
            _md(step.where or "the whole project"),
            _md(step.todo),
        ]
        for step in scored.next_steps[:NEXT_STEPS]
    ]
    return ["", "### Next steps", "", *_table(["Points", "Gate", "Where", "What to do"], body)]


def _lost_slots(slots: Sequence[Lost]) -> str:
    named = [_md(lost.describe()) for lost in slots[:LOST_SLOTS]]
    if len(slots) > LOST_SLOTS:
        named.append(f"and {len(slots) - LOST_SLOTS} more")
    return "<br>".join(named)


def _losses(scored: Score) -> list[str]:
    if not (found := scored.losses()):
        return []
    body = [
        [f"-{in_points(each.points)}", _md(each.title), _in_cell(each.correct), _lost_slots(each.slots)]
        for each in found
    ]
    return ["", "### Where points are lost", "", *_table(["Points", "Cause", "What corrects it", "Slots"], body)]


def score_section(scored: Score) -> list[str]:
    """`## Score`: the summary, then tables of the breakdown, next steps and where points are lost."""
    head, _, rest = scored.summary().partition(" · ")
    summary = f"**{head}** · {_md(rest)}" if rest else f"**{head}**"
    return ["## Score", "", summary, *_breakdown(scored), *_next_steps(scored), *_losses(scored)]


_FOOTER = f"What each check looks for, why it matters and how to fix it: [the Checks page]({CHECKS_PAGE})."


def _joined(sections: Sequence[list[str]]) -> str:
    shown = [lines for lines in sections if lines]
    if not shown:
        return ""
    return "\n".join(["\n".join(_HEAD) + "\n", *("\n".join(lines) + "\n" for lines in [*shown, [_FOOTER]])])


def _summed_up(reports: Sequence[Report], scored: Score | None, where: Where, length: int) -> str:
    """The results past `MOST_CHARACTERS`: the score, then one line per finding, and where the rest is."""
    report = f"the HTML report among [the run's artifacts]({where.run})" if where.run else "the HTML report (`--html`)"
    note = [f"The full results are {length:,} characters, too many for a comment: see {report}."]
    findings = [
        f"- {MARKS[found.result.status]} {_check(found.check.name)}: {_md(found.result.message)}"
        for found in reports
        if found.result.status in FINDINGS
    ]
    return _joined([note, score_section(scored) if scored is not None else [], ["## Findings", "", *findings]])


def render_grid(reports: Sequence[Report], *, scored: Score | None = None, where: Where | None = None) -> str:
    """Render the reports as Markdown; summed up past `MOST_CHARACTERS`."""
    at = where or Where()
    full = _joined(
        [
            score_section(scored) if scored is not None else [],
            _grid_section(reports),
            _whole_project_section(reports),
            _findings_section(reports, at.git),
        ]
    )
    return full if len(full) <= MOST_CHARACTERS else _summed_up(reports, scored, at, len(full))
