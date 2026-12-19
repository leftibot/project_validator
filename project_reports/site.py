"""The project reports' pages, for the documentation site (`tests/build_site.py --project-reports DATA`) to render with
its navigation and style: each page's source by site path (a title heading, then HTML), and the files served as they
are.

    project-reports/index.html                     every project's report, by name, with tabs to filter
    project-reports/projects/<owner>--<repo>.html  a project: its score, history, what changed, next steps, every gate
    project-reports/reports/<owner>--<repo>.html   its full HTML report, from the night it was scored
    project-reports/badges/<owner>--<repo>.json    a shields.io endpoint: `project_validator | 91%`
    project-reports/data/latest.json               every project's numbers, for anyone to use (the `project-reports`
                                                   JSON format: project_validator/schemas)

The index is a directory of reports, not a ranking (upstream #455): sorted by name, sortable by any column, with no
position, and each row's change is the project's own since its last report. Tabs filter it by language, by kind (the
entry's) and by size (`SIZES`, by the product's lines of code); the site's script (`views/assets/site.js`) filters and
sorts it, keeping both in the address. Everything the projects supply is escaped.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from project_reports import Entry
from project_reports.history import latest, movement, points_since, previous, read_history, scored
from project_validator.addresses import checks_url
from project_validator.cli import versioned
from project_validator.core import Status
from project_validator.score import SCORE_VERSION, floor_percent
from project_validator.views.html import Slot, bar, e, losses_table, pill, ring, slot_place, steps_table, table

# Where the pages are on the site.
SITE = "project-reports"
NEXT_STEPS = 10
# The sizes a project's product code is filtered by, by its lines: under each bound, that size; past the last, large.
SIZES = ((10_000, "small"), (100_000, "medium"))
LARGE = "large"
SPARKLINE_NIGHTS = 60
# A badge's color, by the quarter of the gates in place: the last, bright green, is every gate in place.
_BADGE_COLORS = ("red", "orange", "yellow", "yellowgreen", "brightgreen")
_BADGE_BAND = 25


def size(lines: object) -> str:
    """The size a project of `lines` lines of product code is filtered by; "" when it was never measured."""
    if not isinstance(lines, int):
        return ""
    return next((name for bound, name in SIZES if lines < bound), LARGE)


def percent(value: object) -> str:
    """A score's percent as the pages show it: floored, so 99.9% is never shown as 100%."""
    return f"{math.floor(round(float(value), 6))}%" if isinstance(value, int | float) else "-"


def _score(result: Mapping[str, object]) -> Mapping[str, object] | None:
    return scored(result)


def _unscored(result: Mapping[str, object]) -> str:
    """Why a result has no score to show: its error, or the earlier score version that scored it."""
    found = result.get("score")
    if isinstance(found, dict):
        return f"scored by score version {found.get('version')}; this version scores it next"
    return str(result.get("error", "no result"))


def _slug(name: str) -> str:
    return name.replace("/", "--")


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _score_cell(scored: Mapping[str, object] | None) -> str:
    if scored is None:
        return '<span class="muted">-</span>'
    return f'<div class="scorebar">{bar(_number(scored["percent"]))}<strong>{percent(scored["percent"])}</strong></div>'


def _row(result: Mapping[str, object], before: Mapping[str, object] | None, changes: Sequence[str], kind: str) -> str:
    """A project's row: what a column is sorted by, when it is not its text, is the cell's `data-sort`."""
    name, language, scored = str(result["name"]), str(result["language"]), _score(result)
    seed = ' <span class="chip">seed</span>' if result.get("seed") else ""
    if scored is None:
        status = f'<span class="pill run-error">error</span> <span class="muted">{e(result.get("error", ""))}</span>'
    else:
        status = f'<span class="muted">{e(", ".join(changes) or "-")}</span>'
    lines, sized = result.get("lines"), size(result.get("lines"))
    measured = f'{e(sized)} <span class="muted">{lines:,} lines</span>' if isinstance(lines, int) else ""
    percent_sort = _number(scored["percent"]) if scored else -1
    return (
        f'<tr data-language="{e(language)}" data-kind="{e(kind)}" data-size="{e(sized)}">'
        f'<td><a href="projects/{e(_slug(name))}.html"><strong>{e(name)}</strong></a>{seed}</td>'
        f'<td>{e(language)}</td><td>{e(kind)}</td><td data-sort="{lines if isinstance(lines, int) else -1}">'
        f'{measured}</td><td data-sort="{percent_sort}">{_score_cell(scored)}</td>'
        f'<td data-sort="{points_since(before, result) or 0.0}">{status}</td></tr>'
    )


def _tab_group(name: str, everything: str, values: Sequence[str]) -> str:
    """A row of toggle buttons that filters the index by `name` (language, kind, size): one for every project, one per
    value; the one pressed says so (`aria-pressed`), and the row is a group named for what it filters."""
    buttons = [
        f'<button type="button" class="tab" data-filter="{name}" data-value="" aria-pressed="true">{everything} '
        f'<span class="n">{len(values)}</span></button>'
    ]
    for value in sorted(set(values), key=str.lower):
        buttons.append(
            f'<button type="button" class="tab" data-filter="{name}" data-value="{e(value)}" aria-pressed="false">'
            f'{e(value)} <span class="n">{values.count(value)}</span></button>'
        )
    return f'<div class="tabs" role="group" aria-label="Filter by {name}">{"".join(buttons)}</div>'


def _tabs(results: Sequence[Mapping[str, object]], kinds: Mapping[str, str]) -> str:
    sized = [size(result.get("lines")) for result in results]
    return (
        _tab_group("language", "All languages", [str(result["language"]) for result in results])
        + _tab_group("kind", "All kinds", [kinds[str(result["name"])] for result in results])
        + _tab_group("size", "All sizes", [found for found in sized if found])
    )


# The index's columns, and whether each sorts by number or by text.
COLUMNS = (
    ("Project", "text"),
    ("Language", "text"),
    ("Kind", "text"),
    ("Size", "number"),
    ("Score", "number"),
    ("Since the last report", "number"),
)


INTRO = (
    "Reports on open-source projects that opted in, refreshed every night by the latest validator. Each project's "
    "page says where it loses points and what to do next. **100% means every quality gate that applies to the "
    "project is in place**; complementary tools earn extra credit above it ([how the score works](../docs/score.md)). "
    "The score measures tooling, not code quality. Seeds await a maintainer's confirmation. "
    "[How to add your project's report](../project_reports/README.md)."
)


def _alphabetical(results: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    return sorted(results, key=lambda result: str(result["name"]).lower())


def _head() -> str:
    """The index's column headings, each a button that sorts by it; the projects come by name first."""
    return "".join(
        f'<th scope="col" data-type="{kind}"{' aria-sort="ascending"' if label == COLUMNS[0][0] else ""}>'
        f'<button type="button">{label}</button></th>'
        for label, kind in COLUMNS
    )


def index(
    listed: Sequence[Entry],
    results: Mapping[str, Mapping[str, object]],
    changes: Mapping[str, list[str]],
    before: Mapping[str, Mapping[str, object] | None] | None = None,
) -> str:
    """Every listed project's report, by name; each row's change is against its report `before` (by name)."""
    earlier = before or {}
    shown = [results[entry.name] for entry in listed if entry.name in results]
    if not shown:
        cards = "".join(
            f'<div class="card"><a href="{e(entry.url)}"><strong>{e(entry.name)}</strong></a>'
            f'<div class="muted">{e(entry.language)}</div></div>'
            for entry in listed
        )
        return (
            f'# Project reports\n\n{INTRO}\n\n<div class="report-index"><h2>No nightly results yet</h2>'
            f'<div class="grid three">{cards}</div></div>\n'
        )
    kinds = {entry.name: entry.kind for entry in listed}
    names = [str(result["name"]) for result in _alphabetical(shown)]
    rows = "".join(_row(results[name], earlier.get(name), changes[name], kinds[name]) for name in names)
    return (
        f'# Project reports\n\n{INTRO}\n\n<div class="report-index">{_tabs(shown, kinds)}'
        '<div class="card table-wrap"><table class="reports"><caption class="sr-only">Every project\'s report</caption>'
        f"<thead><tr>{_head()}</tr></thead><tbody>{rows}</tbody>"
        "</table></div></div>\n"
    )


def sparkline(values: Sequence[float], width: int = 240, height: int = 40) -> str:
    """An inline SVG of the values (the score's percent) over the nights, oldest first, from 0 to 100% (or the most
    extra credit)."""
    if len(values) < 2:
        return ""
    top = max(100.0, *values)
    step = width / (len(values) - 1)
    points = " ".join(f"{index * step:.1f},{height - value / top * height:.1f}" for index, value in enumerate(values))
    return (
        f'<svg class="sparkline" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="the score over the last {len(values)} nights">'
        f'<polyline fill="none" stroke="currentColor" stroke-width="2" points="{points}"/></svg>'
    )


def _report_path(name: str) -> str:
    """Where a project's full report is, from its page."""
    return f"../reports/{_slug(name)}.html"


def breadcrumb(*parts: tuple[str, str]) -> str:
    """Where a page is among the project reports (upstream #551 N8): each part's link and name, the last one the page
    itself."""
    *above, (_, here) = parts
    links = "".join(f'<a href="{e(url)}">{e(name)}</a> &rsaquo; ' for url, name in above)
    return f'<nav class="breadcrumb" aria-label="Breadcrumb">{links}<span aria-current="page">{e(here)}</span></nav>'


def _facts(entry: Entry | None, result: Mapping[str, object], report: bool) -> str:
    name = str(result["name"])
    url = entry.url if entry else f"https://github.com/{name}"
    facts = [f'<a href="{e(url)}">{e(name)}</a>, a {e(result["language"])} project']
    if result.get("seed"):
        facts.append("a seed, awaiting a maintainer's confirmation")
    if commit := result.get("commit"):
        facts.append(f'commit <a href="{e(url)}/commit/{e(commit)}"><code>{e(str(commit)[:12])}</code></a>')
    scored = _score(result)
    version = f", score version {e(scored['version'])}" if scored else ""
    facts.append(
        f"evaluated {e(result.get('evaluated', '?'))} by validator <code>{e(str(result.get('validator'))[:12])}</code>"
        f"{version}"
    )
    if unknowns := result.get("unknowns"):
        checks = "check" if unknowns == 1 else "checks"
        facts.append(f"{e(unknowns)} {checks} judged by what could be read (--allow-unknown): validator gaps to fix")
    if report:
        facts.append(f'<a href="{e(_report_path(name))}"><strong>the full report →</strong></a>')
    return "".join(f"<li>{fact}</li>" for fact in facts)


def gate_link(report: str | None) -> Callable[[Slot], str]:
    """How a project's page shows a slot's check (upstream #551 L3): linked to its place in the project's full report
    (`report`, when one was kept), and to what it means on the Checks page."""

    def gate(slot: Slot) -> str:
        name = f"<code>{e(slot['check'])}</code>"
        shown = f'<a href="{e(report)}#{e(slot_place(slot))}">{name}</a>' if report else name
        return f'{shown} <a class="aside" href="{e(checks_url(str(slot["check"])))}">what it means ↗</a>'

    return gate


def losses_card(scored: Mapping[str, object], report: str | None = None) -> str:
    """Where the score loses its points, by cause, and what corrects each: nothing for a night recorded before the
    score said."""
    found = scored.get("losses")
    if not isinstance(found, list) or not found:
        return ""
    return f'<h2>Where points are lost</h2><div class="card">{losses_table(found, gate_link(report), NEXT_STEPS)}</div>'


def _next_steps(scored: Mapping[str, object], report: str | None) -> str:
    found = scored.get("next_steps")
    steps = found if isinstance(found, list) else []
    if not steps:
        return "<p>Every quality gate that applies is in place.</p>"
    more = f'<p class="muted">And {len(steps) - NEXT_STEPS} more.</p>' if len(steps) > NEXT_STEPS else ""
    return steps_table(steps[:NEXT_STEPS], gate_link(report)) + more


def _cell_row(cell: Mapping[str, object], gate: Callable[[Slot], str]) -> tuple[str, ...]:
    found = cell["tools"]
    tools = "".join(f'<span class="tool">{e(tool)}</span>' for tool in found) if isinstance(found, list) else ""
    extra = f" +{e(cell['extra'])}" if cell.get("extra") else ""
    return (
        gate(cell),
        e(cell["ecosystem"] or "the project"),
        e(cell["unit"] or "-"),
        e(cell["tier"]),
        pill(Status(str(cell["status"]))),
        f'<span class="tools">{tools}</span>' if tools else '<span class="muted">-</span>',
        f"{e(cell['filled'])} of {e(cell['weight'])}{extra}",
    )


def _cells(scored: Mapping[str, object], report: str | None) -> str:
    found = scored.get("cells")
    cells = found if isinstance(found, list) else []
    ordered = sorted(cells, key=lambda cell: (cell["check"], cell["unit"], cell["ecosystem"]))
    headers = ("Gate", "Language", "Unit", "Code", "Status", "Tools", "Filled")
    gate = gate_link(report)
    return table(headers, [_cell_row(cell, gate) for cell in ordered], "Every gate", [slot_place(c) for c in ordered])


def _history(history: Sequence[Mapping[str, object]]) -> str:
    values = [
        float(value)
        for night in history
        if night.get("version") == SCORE_VERSION and isinstance(value := night.get("percent"), int | float)
    ]
    drawn = sparkline(values[-SPARKLINE_NIGHTS:], width=520, height=80)
    return drawn or '<p class="muted">The history starts after a second night.</p>'


def _badge_section(badge_url: str) -> str:
    image = f"![project_validator score](https://img.shields.io/endpoint?url={badge_url})"
    return (
        f'<h2>Badge</h2><div class="card"><p><img alt="project_validator score" '
        f'src="https://img.shields.io/endpoint?url={e(badge_url)}"></p><pre><code>{e(image)}</code></pre></div>'
    )


def project_page(
    entry: Entry | None,
    result: Mapping[str, object],
    history: Sequence[Mapping[str, object]],
    changes: Sequence[str],
    badge_url: str,
    *,
    report: bool = False,
) -> str:
    """A project's page: its score and the facts of its night, then where it loses points and its next steps, then
    its history and what changed, and every gate."""
    name = str(result["name"])
    title = f"# {e(name)}\n\n{breadcrumb(('../index.html', 'Project reports'), ('', name))}\n\n"
    scored = _score(result)
    facts = f'<ul class="facts-list">{_facts(entry, result, report)}</ul>'
    if scored is None:
        return title + f'<div class="card">{facts}<p>Not scored tonight: {e(_unscored(result))}</p></div>\n'
    value = _number(scored["percent"])
    kept = _report_path(name) if report else None
    since = "".join(f"<li>{e(change)}</li>" for change in changes) or "<li>No change.</li>"
    return title + (
        f'<div class="card project-hero">{ring(value, f"score {value:.0f} percent")}<div>'
        f'<div class="chips"><span class="chip">{e(_gates(scored))}</span></div>{facts}</div></div>'
        f"{losses_card(scored, kept)}"
        f'<h2>Next steps</h2><div class="card">{_next_steps(scored, kept)}</div>'
        f'<div class="grid two" style="margin-top:1rem"><div class="card"><h3>The score, night by night</h3>'
        f'{_history(history)}</div><div class="card"><h3>Since the last report</h3><ul>{since}</ul></div></div>'
        f'<h2>Every gate</h2><div class="card">{_cells(scored, kept)}</div>{_badge_section(badge_url)}\n'
    )


def _gates(scored: Mapping[str, object]) -> str:
    """The score's summary without the percent the page shows already: `31 of 51 gates in place`."""
    return " · ".join(str(scored["summary"]).split(" · ")[1:])


def badge(result: Mapping[str, object]) -> dict[str, object]:
    """A shields.io endpoint for the project's README."""
    scored = _score(result)
    if scored is None:
        return {"schemaVersion": 1, "label": "project_validator", "message": "error", "color": "lightgrey"}
    band = min(floor_percent(_number(scored["percent"])) // _BADGE_BAND, len(_BADGE_COLORS) - 1)
    return {
        "schemaVersion": 1,
        "label": "project_validator",
        "message": percent(scored["percent"]),
        "color": _BADGE_COLORS[band],
    }


def _summary(result: Mapping[str, object], kind: str) -> dict[str, object]:
    scored = _score(result) or {}
    return {
        "name": result["name"],
        "language": result["language"],
        "kind": kind,
        "lines": result.get("lines"),
        "size": size(result.get("lines")),
        "commit": result.get("commit"),
        "evaluated": result.get("evaluated"),
        "score_version": scored.get("version"),
        **{key: scored.get(key) for key in ("percent", "filled", "slots")},
    }


def _kept_report(data: Path | None, slug: str) -> str | None:
    """The project's full HTML report from its last night, when one was kept."""
    report = data / "reports" / f"{slug}.html" if data else None
    return report.read_text(encoding="utf-8") if report is not None and report.is_file() else None


def with_way_back(report: str, name: str) -> str:
    """A project's full report, with a breadcrumb back to its page and to the index at the top of its content
    (upstream #551 N8); as it was, when it has no `<main>` to put one in."""
    trail = breadcrumb(
        ("../index.html", "Project reports"), (f"../projects/{_slug(name)}.html", name), ("", "Full report")
    )
    return report.replace("<main>", "<main>" + trail.replace('class="breadcrumb"', 'class="breadcrumb wrap"'), 1)


def build(listed: Sequence[Entry], data: Path | None, pages_url: str) -> tuple[dict[str, str], dict[str, str]]:
    """The project reports' pages (by site path) and their other files (text by site path), from the results in `data`
    (none yet when it is None or empty). `pages_url` is where the site is published, for the badges."""
    results = latest(data) if data is not None else {}
    by_name = {entry.name: entry for entry in listed}
    current = {name: result for name, result in results.items() if name in by_name}
    before = {name: previous(data, _slug(name)) if data else None for name in current}
    changes = {name: movement(before[name], result) for name, result in current.items()}
    pages = {f"{SITE}/index.html": index(listed, current, changes, before)}
    files: dict[str, str] = {}
    for name, result in current.items():
        slug = _slug(name)
        history = read_history(data / "history" / f"{slug}.jsonl") if data else []
        if (kept := _kept_report(data, slug)) is not None:
            files[f"{SITE}/reports/{slug}.html"] = with_way_back(kept, name)
        badge_url = f"{pages_url.rstrip('/')}/{SITE}/badges/{slug}.json"
        pages[f"{SITE}/projects/{slug}.html"] = project_page(
            by_name[name], result, history, changes[name], badge_url, report=kept is not None
        )
        files[f"{SITE}/badges/{slug}.json"] = json.dumps(badge(result), sort_keys=True) + "\n"
    summaries = [_summary(result, by_name[str(result["name"])].kind) for result in _alphabetical([*current.values()])]
    latest_json = versioned("project-reports", summaries)
    files[f"{SITE}/data/latest.json"] = json.dumps(latest_json, indent=2, sort_keys=True) + "\n"
    return pages, files


__all__ = [
    "badge",
    "breadcrumb",
    "build",
    "gate_link",
    "index",
    "percent",
    "project_page",
    "size",
    "sparkline",
    "with_way_back",
]
