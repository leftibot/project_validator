"""The HTML report: one self-contained file (no network, nothing to install) with everything the analysis knows.

Sections: overview (score, gates, next steps), what was detected, results by category, a check-by-place matrix, points
lost, next steps, the facts (searchable, linked to the web when the remote is known) and the run.

Everything the project supplies is escaped; the facts travel as JSON in a script element, rendered by the page's script.
"""

from __future__ import annotations

import html
import inspect
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import cast

from project_validator.addresses import (
    check_id,
    checks_url,
    ecosystem_url,
    language_id,
    loss_id,
    place_id,
    step_id,
)
from project_validator.analysis import Analysis, Git, file_url, folder_url
from project_validator.core import Detail, Placed, Status
from project_validator.ecosystems import link, page_of
from project_validator.explanations import why
from project_validator.facts import as_dict
from project_validator.facts.jobs import Job
from project_validator.losses import NAMED_NOTE, NAMED_TITLE, in_points, named_entries
from project_validator.project_map import LanguageFiles
from project_validator.runner import Report
from project_validator.score import AUXILIARY, UNREAD_GATE, NextStep, Score, floor_percent, where
from project_validator.views.common import (
    ABOUT_NOTE,
    ABOUT_TITLE,
    NOTES_TITLE,
    OUTCOMES,
    STATUS_ORDER,
    SYMBOLS,
    ScoreRow,
    about_rows,
    branch_label,
    ci_summary,
    counts,
    credit,
    dedupe,
    ecosystems,
    fact_kinds,
    file_count,
    grouped,
    is_skipped,
    judged_places,
    language_views,
    place_count,
    place_label,
    reach_lines,
    reading,
    role_directories,
    role_judgement,
    role_line,
    score_parts,
    shown_places,
    summary,
    units,
    unrecognised,
)
from project_validator.views.theme import STYLESHEET, THEME_SCRIPT, asset
from project_validator.words import CODE, counted, folder

UNIT_HEADERS = ("Directory", "Role", "Built with", "Languages and formats")
JOB_HEADERS = ("Job", "OS", "Compilers", "Toolchains", "Builds", "Configurations")
SECTIONS = (
    ("overview", "Overview"),
    ("detected", "Detected"),
    ("results", "Results"),
    ("matrix", "Matrix"),
    ("lost", "Points lost"),
    ("next", "Next steps"),
    ("facts", "Facts"),
    ("run", "Run"),
    ("notes", "Notes"),
)


def e(value: object) -> str:
    """`value` as HTML text."""
    return html.escape(str(value), quote=True)


def with_code(value: str) -> str:
    """`value` as HTML text, each span Markdown marks as code (`|| true`) shown as code."""
    return CODE.sub(r"<code>\1</code>", e(value))


def pill(status: Status) -> str:
    return f'<span class="pill s-{status}">{SYMBOLS[status]} {status}</span>'


def ring(percent: float, label: str) -> str:
    radius, width = 52, 12
    circumference = 2 * math.pi * radius
    shown = min(percent, 100.0)
    offset = circumference * (1 - shown / 100)
    colour = "var(--pass)" if percent >= 100 else "var(--accent)" if percent >= 50 else "var(--warn)"
    return (
        f'<div class="ring" role="img" aria-label="{e(label)}"><svg viewBox="0 0 128 128">'
        f'<circle class="track" cx="64" cy="64" r="{radius}" fill="none" stroke-width="{width}"/>'
        f'<circle class="value" cx="64" cy="64" r="{radius}" fill="none" stroke="{colour}" stroke-width="{width}" '
        f'stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{offset:.2f}"/></svg>'
        f'<div class="label"><div><strong>{floor_percent(percent)}%</strong><span>score</span></div></div></div>'
    )


def bar(percent: float) -> str:
    return f'<div class="bar"><span style="width:{max(0.0, min(percent, 100.0)):.1f}%"></span></div>'


# --- the sections


def _status_chips(analysis: Analysis) -> str:
    found = counts(analysis.reports)
    return "".join(
        f'<span class="chip s-{status}"><span class="dot"></span>{found[status]} {OUTCOMES[status]}</span>'
        for status in STATUS_ORDER
        if found[status]
    )


def _score_chips(scored: Score) -> str:
    chips = [
        f'<span class="chip">{scored.in_place()}</span>',
    ]
    if scored.extra:
        chips.append(f'<span class="chip">+{credit(scored.extra)} extra credit</span>')
    if scored.held:
        chips.append(f'<span class="chip">+{credit(scored.held)} extra credit held until 100%</span>')
    return "".join(chips)


def _commit(analysis: Analysis) -> str:
    """`main @ 1a2b3c4d5e`, linked to the commit on the web when the remote is known."""
    git = analysis.git
    if not git.commit:
        return ""
    short = f"<code>{e(git.commit[:10])}</code>"
    linked = f'<a href="{e(f"{git.web}/commit/{git.commit}")}">{short}</a>' if git.web else short
    return f'<div class="where">{e(branch_label(git))} @ {linked}</div>'


def _hero(analysis: Analysis) -> str:
    scored = analysis.score
    drawn = ring(scored.percent, f"score {scored.percent:.0f} percent") if scored is not None else ""
    chips = (_score_chips(scored) if scored is not None else "") + _status_chips(analysis)
    return (
        f'<section class="hero wrap" id="overview"><div class="card">{drawn}<div>'
        f"<h1>{e(analysis.display_name)}</h1>"
        f"{_commit(analysis)}"
        f'<div class="chips">{chips}</div>'
        f"</div></div></section>"
    )


def _breakdown(rows: Sequence[ScoreRow]) -> str:
    cells = (
        f'<div>{e(name)}</div>{bar(percent)}<div class="muted" style="text-align:right">{floor_percent(percent)}%</div>'
        for name, percent, _, _ in rows
    )
    return f'<div class="breakdown">{"".join(cells)}</div>'


def _top_steps(scored: Score, git: Git) -> str:
    items = []
    for step in scored.next_steps[:5]:
        where = f" <span class=muted>({e(step.where)})</span>" if step.where else ""
        todo = f"<br><span class=muted>{with_code(step.todo)}</span>" if step.todo else ""
        items.append(
            f'<li><strong style="color:var(--pass)">+{step.points:.1f}</strong> {_place_link(step, git)}{where}{todo}'
            "</li>"
        )
    return (
        f'<ol style="padding-left:1.2rem;margin:0">{"".join(items)}</ol>' if items else "<p>Every gate is in place.</p>"
    )


# The report's terms, defined once on the score's card and linked from the explanation.
GLOSSARY = (
    ("gate", "a practice the validator checks for, such as tests that run in CI or a static analyser."),
    ("unit", "a part of the project with a build of its own: the root, or a folder with its own build file."),
    ("slot", "one gate for one language in one unit, or for the whole project: a pass fills it, a warning half."),
    (
        "auxiliary code",
        "tests, the documentation site's code, and code .project_validator.toml names: it weighs half; its failures "
        "are failures. Examples are product.",
    ),
    ("reach", "how much of the product's code a tool reads: a tool that reads part of it fills that part."),
    ("extra credit", "points above 100% for a second analyser, scanner or fuzzer, once every gate is in place."),
)


def term_anchor(term: str) -> str:
    """Where the glossary defines `term`: `term-auxiliary-code`."""
    return "term-" + term.replace(" ", "-")


def _term(term: str, said: str = "") -> str:
    """`term` (or how the sentence `said` it), linked to its definition."""
    return f'<a class="term" href="#{term_anchor(term)}">{e(said or term)}</a>'


SCORE_EXPLAINED = (
    f"100% means every quality gate that applies is in place, for each language in each {_term('unit')} of the "
    f"project. Each {_term('gate')} in one place is a {_term('slot')}: a pass fills it, a warning half. "
    f"{_term('auxiliary code', 'Auxiliary code')} weighs half, and a tool fills a slot as far as its "
    f"{_term('reach')} goes. A second analyser, scanner or fuzzer earns {_term('extra credit')} above 100%, once "
    "every gate is in place."
)


def _glossary() -> str:
    terms = "".join(f'<dt id="{term_anchor(term)}">{e(term)}</dt><dd>{e(meaning)}</dd>' for term, meaning in GLOSSARY)
    return f'<details class="glossary"><summary>What the words mean</summary><dl>{terms}</dl></details>'


def _overview(analysis: Analysis) -> str:
    scored = analysis.score
    if scored is None:
        return ""
    breakdowns = "".join(
        f"<h3>Gates in place, by {heading}</h3>{_breakdown(rows)}" for heading, rows in score_parts(scored)
    )
    return (
        '<div class="wrap grid two">'
        f'<div class="card">{breakdowns}'
        f'<p class="muted" style="font-size:.85rem;margin-bottom:0">{SCORE_EXPLAINED}</p>{_glossary()}</div>'
        f'<div class="card"><h3>Next steps</h3>{_top_steps(scored, analysis.git)}'
        '<p style="margin-bottom:0"><a href="#next">All next steps →</a></p></div>'
        "</div>"
    )


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], caption: str, ids: Sequence[str] = ()) -> str:
    """A table of `rows` under `headers`, with a screen-reader `caption`; row i gets `ids[i]` when given (see
    `project_validator.addresses`)."""
    head = "".join(f'<th scope="col">{e(header)}</th>' for header in headers)
    body = "".join(
        _row_start(ids[index] if index < len(ids) else "") + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for index, row in enumerate(rows)
    )
    return (
        f'<div class="table-wrap"><table><caption class="sr-only">{e(caption)}</caption><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def _row_start(row_id: str) -> str:
    return f'<tr id="{e(row_id)}">' if row_id else "<tr>"


def _ecosystem_page(name: str, check: str = "") -> str | None:
    """The site's page on what `name`'s ecosystem accepts (for `check`, if given); for a plugin's ecosystem, which has
    no page, the official page it links (upstream #411, #551 L1)."""
    page = page_of(name)
    return ecosystem_url(page, check) if page else None if check else link(name)


def _linked_name(name: str) -> str:
    """A language or format's name, linked to its ecosystem's page (`_ecosystem_page`)."""
    strong = f"<strong>{e(name)}</strong>"
    url = _ecosystem_page(name)
    return f'<a href="{e(url)}">{strong}</a>' if url else strong


def _languages_card(analysis: Analysis) -> str:
    rows = ((_linked_name(label), e(signals)) for label, signals in ecosystems(analysis))
    found = unrecognised(analysis)
    extra = f'<p class="muted">Not recognised: {e(found)}</p>' if found else ""
    listed = table(("Language or format", "Recognised by"), rows, "Languages and formats")
    return f'<div class="card"><h3>Languages and formats</h3>{listed}{extra}</div>'


def _linked_folder(analysis: Analysis, directory: str) -> str:
    """A folder's name, linked to it on the web when possible."""
    name = e(folder(directory))
    url = folder_url(analysis.git, directory)
    return f'<a href="{e(url)}">{name}</a>' if url else name


def _linked_places(analysis: Analysis, found: LanguageFiles) -> str:
    shown, rest = shown_places(found)
    places = (f"{_linked_folder(analysis, place.directory)} {e(place_count(place))}" for place in shown)
    return ", ".join(places) + e(rest)


def _language_link(language: str) -> str:
    """A language's name, linked to its own view (see `_language_views`)."""
    return f'<a href="#{language_id(language)}"><strong>{e(language)}</strong></a>'


def _files_card(analysis: Analysis) -> str:
    files = analysis.structure.files if analysis.structure else ()
    rows = ((_language_link(found.language), e(file_count(found)), _linked_places(analysis, found)) for found in files)
    listed = table(("Language or format", "Files", "Where"), rows, "Where the files are")
    return f'<div class="card" style="margin-top:1rem"><h3>Where the files are</h3>{listed}</div>'


def _reach_card(analysis: Analysis) -> str:
    """Which tools reach each product folder of each language (upstream #333); "" when no tool runs."""
    if not (reached := reach_lines(analysis)):
        return ""
    listed = table(
        ("Language or format", "What the tools reach"),
        ((e(where), e(found)) for where, found in reached),
        "What the tools reach",
    )
    return f'<div class="card" style="margin-top:1rem"><h3>What the tools reach</h3>{listed}</div>'


def _units_card(analysis: Analysis) -> str:
    rows = (
        (f"<code>{e(directory)}</code>", e(role), e(systems), e(names))
        for directory, role, systems, names in units(analysis)
    )
    return f'<div class="card"><h3>Units</h3>{table(UNIT_HEADERS, rows, "Units")}</div>'


ROLES_EXPLAINED = (
    "Every source outside vendored code is judged as the product, examples included, unless it is tests, the "
    "documentation site's, or named under <code>[auxiliary]</code> in <code>.project_validator.toml</code> "
    "(<code>--auxiliary</code> tries a name out): auxiliary code weighs half in the score, is not asked for the "
    "product's own gates, and <code>--require-tier core</code> leaves it out of the exit."
)


def _roles_card(analysis: Analysis, vendored: Sequence[str]) -> str:
    rows = (
        (
            e(role_line(found).split(":", 1)[0]),
            e(role_directories(found)),
            str(found.files),
            e(", ".join(found.languages) or "-"),
            e(role_judgement(found)),
        )
        for found in analysis.roles
    )
    more = f" and {len(vendored) - 8} more" if len(vendored) > 8 else ""
    listed = f'<p class="muted">Vendored (never judged): {e(", ".join(vendored[:8]) + more)}</p>' if vendored else ""
    return (
        f'<div class="card" style="margin-top:1rem"><h3>Code by role</h3>'
        f'<p class="muted" style="margin-top:0">{ROLES_EXPLAINED}</p>'
        f"{table(('Role', 'Where', 'Files', 'Languages', 'Judged'), rows, 'Code by role')}{listed}</div>"
    )


def _job_row(job: Job) -> tuple[str, ...]:
    def listed(values: Iterable[object]) -> str:
        return e(", ".join(sorted(map(str, values))) or "-")

    return (
        e(job.name),
        e(job.os or "-"),
        listed(job.compilers),
        listed(job.toolchains),
        listed(job.ecosystems),
        listed(job.configurations),
    )


def _ci_card(analysis: Analysis, jobs: Sequence[Job]) -> str:
    return (
        f'<div class="card" style="margin-top:1rem"><h3>CI <span class="muted" style="font-weight:400">'
        f"{e(ci_summary(analysis))}</span></h3>{_jobs([_job_row(job) for job in jobs], len(jobs))}</div>"
    )


def _about_card(analysis: Analysis) -> str:
    """What is shown of the project but not judged (upstream #412); "" when there is none."""
    if not (rows := about_rows(analysis)):
        return ""
    return (
        f'<div class="card" style="margin-top:1rem" id="about"><h3>{e(ABOUT_TITLE)} '
        f'<span class="muted" style="font-weight:400">{e(ABOUT_NOTE)}</span></h3>'
        f"{table(('What', 'Shown'), [(e(label), e(text)) for label, text in rows], ABOUT_TITLE)}</div>"
    )


NO_CHECK = '<p class="muted">No check judges it.</p>'


def _check_link(name: str) -> str:
    return f'<a href="#{check_id(name)}">{e(name)}</a>'


def _place_link(slot: NextStep, git: Git) -> str:
    """A slot's check, linked to its place's row in the check's result; an unread item linked to its file on the web
    when possible."""
    if slot.unread:
        url = file_url(git, slot.where)
        return f'<a href="{e(url)}">{e(slot.gate)}</a>' if url else e(slot.gate)
    target = place_id(slot.check, slot.ecosystem, slot.unit, auxiliary=slot.tier == AUXILIARY)
    return f'<a href="#{target}"><code>{e(slot.check)}</code></a>'


def _accepts(language: str, check: str) -> str:
    """A link to what the ecosystem of `language` accepts for `check`, when the site has its page."""
    url = _ecosystem_page(language, check)
    return f' <a class="aside" href="{e(url)}">what {e(language)} accepts ↗</a>' if url else ""


def _language_views(analysis: Analysis) -> str:
    """Each language's view (upstream #388): its files, folders and what each check says of it. CSS shows a view when
    its link is followed (`.language-view:target`), without script."""
    views = []
    for view in language_views(analysis):
        places = ", ".join(
            f"{_linked_folder(analysis, place.directory)} {e(place_count(place))}" for place in view.places
        )
        rows = (
            (
                pill(result.status),
                _check_link(result.check) + _accepts(view.language, result.check),
                e(result.message),
                e(result.place),
            )
            for result in view.results
        )
        said = (
            table(("Status", "Check", "What it says", "Where"), rows, f"{view.language}: what each check says")
            if view.results
            else NO_CHECK
        )
        views.append(
            f'<div class="card language-view" id="{language_id(view.language)}"><h3>{_linked_name(view.language)} '
            f'<span class="muted">{e(view.files)}</span></h3><p>{places}</p>{said}</div>'
        )
    return "".join(views)


def _detected(analysis: Analysis) -> str:
    structure = analysis.structure
    if structure is None:
        return (
            f'<section class="wrap" id="detected"><h2>Detected</h2><div class="card">'
            f"<p>The project could not be read: {e(analysis.error)}</p></div></section>"
        )
    return (
        '<section class="wrap" id="detected"><h2>What was detected</h2>'
        f'<div class="grid two">{_languages_card(analysis)}{_units_card(analysis)}</div>'
        f"{_files_card(analysis)}{_reach_card(analysis)}"
        f"{_language_views(analysis)}{_roles_card(analysis, structure.vendored)}{_ci_card(analysis, structure.ci_jobs)}"
        f"{_about_card(analysis)}"
        "</section>"
    )


JOBS_SHOWN = 8  # CI jobs listed before the rest are folded away


def _jobs(rows: Iterable[Sequence[str]], count: int) -> str:
    rows = list(rows)
    if not rows:
        return ""
    shown = table(JOB_HEADERS, rows[:JOBS_SHOWN], "CI jobs")
    if count <= JOBS_SHOWN:
        return shown
    rest = table(JOB_HEADERS, rows[JOBS_SHOWN:], "More CI jobs")
    return f'{shown}<details><summary class="muted">{counted(count - JOBS_SHOWN, "more job")}</summary>{rest}</details>'


DETAILS_SHOWN = 2  # a place's details shown before the rest are folded away


def bullets(items: Iterable[str], kind: str) -> str:
    """The items, HTML already, as a list of `kind` (its class)."""
    return f'<ul class="{kind}">' + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def detail(found: str, git: Git) -> str:
    """A detail as HTML, linked to its file and line on the web (upstream #551 L2); only the detail's own `file` and
    `line` set the link, never its text."""
    where = Detail.of(found).where
    url = file_url(git, where)
    return with_code(found) + (f' <a class="aside" href="{e(url)}">{e(where)} ↗</a>' if url else "")


def _details(details: Sequence[str], git: Git) -> str:
    """A place's details: the first `DETAILS_SHOWN`, the rest folded away; "" when there are none."""
    if not details:
        return ""
    shown = bullets((detail(found, git) for found in details[:DETAILS_SHOWN]), "details")
    if len(details) <= DETAILS_SHOWN:
        return shown
    rest = bullets((detail(found, git) for found in details[DETAILS_SHOWN:]), "details")
    return f'{shown}<details><summary class="muted">{len(details) - DETAILS_SHOWN} more</summary>{rest}</details>'


def _places_table(analysis: Analysis, report: Report) -> str:
    places = judged_places(report) or [
        Placed(  # a check of the whole project
            ecosystem="",
            unit="",  # pragma: no mutate (None reads as "")
            result=report.result,
        )
    ]
    rows = []
    for place in places:
        details = dedupe(place.result.details)
        tools = "".join(f'<span class="tool">{e(tool)}</span>' for tool in place.tools)
        rows.append(
            (
                e(place_label(place) or "the whole project"),
                pill(place.result.status),
                e(place.result.message) + _details(details, analysis.git),
                f'<span class="tools">{tools}</span>' if tools else '<span class="muted">-</span>',
            )
        )
    ids = [
        place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary)) for place in places
    ]
    listed = table(("Where", "Status", "Result", "Tools"), rows, f"{report.check.name}, by place", ids)
    return f'<div class="places">{listed}</div>'


def _check(analysis: Analysis, report: Report) -> str:
    status = report.result.status
    reason = why(report.check.name)
    search = e(f"{report.check.name} {report.result.message} {' '.join(report.result.details)}".lower())
    why_html = f'<div class="why"><strong>Why it matters.</strong> {e(reason.why)}</div>' if reason else ""
    return (
        f'<details class="check s-{status}" id="{check_id(report.check.name)}" data-status="{status}" '
        f'data-search="{search}">'
        f'<summary>{pill(status)}<span class="name">{e(report.check.name)}</span>'
        f'<span class="message">{e(report.result.message)}</span></summary>'
        f'<div class="body">{why_html}'
        f'<p class="muted" style="margin-top:0">Looks for: {e(report.check.description)}</p>'
        f"{_places_table(analysis, report)}{_check_links(analysis.score, report.check.name)}</div></details>"
    )


def _check_links(scored: Score | None, check: str) -> str:
    """Links to where else the report speaks of a check (upstream #551 N4): its next steps and their worth, the first
    cause it loses points to, and its page on the site."""
    steps = scored.steps_for(check) if scored else ()
    links = (
        [f"Worth +{scored.worth(check):.1f}", f'<a href="#{steps[0].id}">in Next steps ↑</a>']
        if scored and steps
        else []
    )
    losses = scored.losses() if scored else ()
    cause = next((each.cause for each in losses if any(lost.check == check for lost in each.slots)), None)
    if cause is not None:
        links.append(f'<a href="#{loss_id(cause)}">in Points lost ↑</a>')
    links.append(f'<a href="{e(checks_url(check))}">what this check means ↗</a>')
    return f'<p class="check-links">{" · ".join(links)}</p>'


def _results(analysis: Analysis) -> str:
    found = counts(analysis.reports)
    filters = "".join(
        f'<button class="filter s-{status}" data-filter="{status}" '
        f'aria-pressed="{str(status is not Status.SKIP).lower()}">'
        f'<span class="dot"></span>{e(OUTCOMES[status])} {found[status]}</button>'
        for status in STATUS_ORDER
        if found[status]
    )
    groups = []
    for group in grouped(analysis.reports):
        tally = " · ".join(
            f"{group.counts[status]} {OUTCOMES[status]}" for status in STATUS_ORDER if group.counts[status]
        )
        checks = "".join(_check(analysis, report) for report in group.reports)
        groups.append(
            f'<div class="category"><h3>{e(group.category)} <span class="count">{e(tally)}</span></h3>{checks}</div>'
        )
    skipped = [report for report in analysis.reports if is_skipped(report)]
    if skipped:
        checks = "".join(_check(analysis, report) for report in skipped)
        groups.append(
            f'<div class="category" data-skipped><h3>Not applicable <span class="count">{len(skipped)}</span></h3>'
            f"{checks}</div>"
        )
    return (
        '<section class="wrap" id="results"><h2>Results</h2>'
        f'<div class="toolbar"><input type="search" id="result-search" placeholder="Filter the results…" '
        f'aria-label="Filter the results">{filters}</div>{"".join(groups)}</section>'
    )


type _Column = tuple[str, str, bool]  # ecosystem, unit, and whether it is the unit's auxiliary code


def _column(place: Placed) -> _Column:
    return place.ecosystem, place.unit, bool(place.auxiliary)


def _matrix_columns(reports: Sequence[Report]) -> list[_Column]:
    """Each (language, unit) a check judged, the root's first, a unit's auxiliary code after its product code."""
    columns = {_column(place): None for report in reports for place in report.result.places}
    return sorted(columns, key=lambda key: (key[1] != ".", key[1], key[0], key[2]))


def _matrix_cell(report: Report, place: Placed | None) -> str:
    if place is None or place.result.status is Status.SKIP:
        return '<td class="none"><span aria-hidden="true">·</span><span class="sr-only">not judged</span></td>'
    status = place.result.status
    label = e(f"{report.check.name}, {place_label(place)}: {status}: {place.result.message}")
    # The cell points at its place's row in the check's result (upstream #550), not at the check.
    target = place_id(report.check.name, place.ecosystem, place.unit, auxiliary=bool(place.auxiliary))
    return (
        f'<td class="cell s-{status}"><a href="#{target}" title="{label}" aria-label="{label}">'
        f"{SYMBOLS[status]}</a></td>"
    )


def _column_names(ordered: Sequence[_Column]) -> list[str]:
    """Each column's heading: its ecosystem, with its unit when there are several, and `(auxiliary)` for a unit's
    auxiliary code beside its product code."""
    several_units = len({unit for _, unit, _ in ordered}) > 1
    product = {(label, unit) for label, unit, auxiliary in ordered if not auxiliary}
    names = []
    for label, unit, auxiliary in ordered:
        name = f"{label} ({AUXILIARY})" if auxiliary and (label, unit) in product else label
        names.append(f"{name} · {unit}" if several_units and unit not in (".", "") else name)
    return names


def _matrix(analysis: Analysis) -> str:
    ordered = _matrix_columns(analysis.reports)
    if not ordered:
        return ""
    head = "".join(f'<th scope="col" class="col"><span>{e(name)}</span></th>' for name in _column_names(ordered))
    rows = []
    for report in analysis.reports:
        by_place = {_column(place): place for place in report.result.places}
        if all(place.result.status is Status.SKIP for place in by_place.values()):
            continue  # no place, or none that it judged
        cells = "".join(_matrix_cell(report, by_place.get(key)) for key in ordered)
        rows.append(f'<tr><th scope="row" class="row">{_check_link(report.check.name)}</th>{cells}</tr>')
    return (
        '<section class="wrap" id="matrix"><h2>Matrix</h2><div class="card table-wrap matrix-wrap" tabindex="0">'
        '<table class="matrix"><caption class="sr-only">Each check\'s result in each language and unit</caption>'
        f'<thead><tr><th scope="col">Check</th>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table>'
        "</div></section>"
    )


type Slot = Mapping[str, object]  # a slot of the score as the JSON holds it: a next step, a cell, a lost slot


def slot_place(slot: Slot) -> str:
    """The id of a slot's place: its JSON `place`, or for older nights one built from check, ecosystem and unit."""
    found = slot.get("place")
    if found:
        return str(found)
    return place_id(
        str(slot["check"]), str(slot["ecosystem"]), str(slot["unit"]), auxiliary=slot.get("tier") == AUXILIARY
    )


def _slot_where(slot: Slot) -> str:
    return where(str(slot["ecosystem"]), str(slot["unit"]))


def _lost_slot(slot: Slot, gate: Callable[[Slot], str]) -> str:
    """`static-analysis C++ 4.2 points; clang-tidy at 0.7`, its check as `gate` shows it."""
    detail = f"; {e(slot['detail'])}" if slot.get("detail") else ""
    return (
        f"{gate(slot)} {e(_slot_where(slot))} "
        f'<span class="muted">{e(in_points(float(str(slot["points"]))))} points</span>{detail}'
    )


def _slots(cause: Slot) -> list[Slot]:
    return cast("list[Slot]", cause["slots"])


def losses_table(losses: Sequence[Slot], gate: Callable[[Slot], str], most: int | None = None) -> str:
    """Where the score loses points, for the report and the project reports (upstream #551 V5): each cause, its fix,
    and its first `most` slots, each check rendered by `gate`."""
    rows = (
        (
            f'<strong style="color:var(--fail)">-{e(in_points(float(str(each["points"]))))}</strong>',
            f"<strong>{e(each['title'])}</strong><br><span class=muted>{with_code(str(each['correct']))}</span>",
            bullets((_lost_slot(slot, gate) for slot in _slots(each)[:most]), "slots"),
        )
        for each in losses
    )
    ids = [loss_id(str(each["cause"])) for each in losses]
    return table(("Points", "Cause", "Slots"), rows, "Where points are lost", ids)


def steps_table(steps: Sequence[Slot], gate: Callable[[Slot], str]) -> str:
    """The next steps, for the report and the project reports (upstream #551 V5): points, check (rendered by `gate`),
    place, status, and what was found with what to do."""
    rows = (
        (
            f'<strong class="plus">+{float(str(step["points"])):.1f}</strong>',
            gate(step) if step["check"] else e(UNREAD_GATE),
            e(_step_where(step) or "the whole project"),
            pill(Status(str(step["status"]))),
            with_code(str(step.get("message") or ""))
            + (f'<br><span class="muted">{with_code(str(step["hint"]))}</span>' if step.get("hint") else ""),
        )
        for step in steps
    )
    ids = [
        str(
            step.get("id")
            or step_id(
                str(step["check"]), str(step["ecosystem"]), str(step["unit"]), auxiliary=step.get("tier") == AUXILIARY
            )
        )
        for step in steps
    ]
    return table(("Points", "Gate", "Where", "Now", "What was found"), rows, "Next steps", ids)


def _step_where(step: Slot) -> str:
    """A step's place, or its unread item's file and line."""
    unread = step.get("unread")
    if isinstance(unread, Mapping):
        # `where` reads only the file and line, so a mutated text would change nothing.
        return Detail(str(unread["text"]), file=unread["file"], line=unread["line"]).where  # pragma: no mutate
    return _slot_where(step)


def _in_report(slot: Slot) -> str:
    """A slot's check, linked to its place's row in the report."""
    return f'<a href="#{slot_place(slot)}"><code>{e(slot["check"])}</code></a>'


def _losses(scored: Score | None) -> str:
    """Where the score loses points: each cause, its fix, and every slot it costs."""
    found = scored.losses() if scored is not None else ()
    named = named_entries(scored.scope) if scored is not None else []
    if not found and not named:
        return ""
    table_ = (
        '<p class="muted" style="margin-top:0">What costs the score its points, by cause, and what corrects each; '
        "together they are everything the score lacks of 100%.</p>"
        f"{losses_table([each.as_dict() for each in found], _in_report)}"
        if found
        else ""
    )
    listed = (
        f'<h3>{e(NAMED_TITLE)}</h3><p class="muted">{e(NAMED_NOTE)}</p>{bullets(map(e, named), "named")}'
        if named
        else ""
    )
    head = '<section class="wrap" id="lost"><h2>Where points are lost</h2><div class="card">'
    return f"{head}{table_}{listed}</div></section>"


def _next_steps(scored: Score | None) -> str:
    if scored is None:
        return ""
    if not scored.next_steps:
        return (
            '<section class="wrap" id="next"><h2>Next steps</h2><div class="card">'
            "<p>Every quality gate that applies is in place.</p></div></section>"
        )
    return (
        '<section class="wrap" id="next"><h2>Next steps</h2><div class="card">'
        '<p class="muted" style="margin-top:0">Each gate not yet in place, with the points filling it is worth; the '
        "most first.</p>"
        f"{steps_table([step.as_dict() for step in scored.next_steps], _in_report)}</div></section>"
    )


def _fact_doc(kind: type) -> str:
    doc = inspect.getdoc(kind) or ""
    return doc.split("\n\n", 1)[0].replace("\n", " ")


def _facts_data(analysis: Analysis) -> str:
    kinds: dict[str, type] = {}
    rows = []
    for fact in analysis.facts.all:
        data = as_dict(fact)
        kind = str(data.pop("kind"))
        kinds.setdefault(kind, type(fact))
        origin = str(data.pop("origin", ""))
        rows.append({"k": kind, "o": origin, "u": file_url(analysis.git, origin), "f": data})
    documented = {kind: _fact_doc(found) for kind, found in kinds.items()}
    payload = {"facts": rows, "kinds": [[kind, n, documented.get(kind, "")] for kind, n in fact_kinds(analysis)]}
    # Escape every "<": in a script element "</" would end it and "<!--" would change its parsing.
    return json.dumps(payload, default=str, separators=(",", ":")).replace("<", "\\u003c")


def _facts(analysis: Analysis) -> str:
    return (
        '<section class="wrap" id="facts"><h2>Facts</h2>'
        '<p class="muted">Everything the validator read from the project, before judging it: the sources and build '
        "files, the CI jobs and the commands each runs, the tools' settings and runs. Each check's answer is built "
        "from these. Pick a kind, or search them all.</p>"
        '<div class="facts"><div class="card kinds" id="fact-kinds"></div>'
        '<div class="card"><div class="toolbar"><input type="search" id="fact-search" '
        'placeholder="Search the facts (a path, a tool, a value)…" aria-label="Search the facts"></div>'
        '<p class="fact-doc" id="fact-doc"></p><div id="fact-list"></div>'
        '<div class="pager"><button id="fact-prev">Previous</button><span class="muted" id="fact-page"></span>'
        '<button id="fact-next">Next</button></div></div></div>'
        f'<script type="application/json" id="facts-data">{_facts_data(analysis)}</script></section>'
    )


def _run(analysis: Analysis) -> str:
    total = sum(stage.found for stage in analysis.stages) or 1
    stages = "".join(
        f'<div class="stage"><div>{e(stage.name)}</div>{bar(100.0 * stage.found / total)}'
        f'<div class="n">{stage.found:,}</div></div>'
        for stage in analysis.stages
    )
    options = "".join(
        f"<tr><td><code>{e(name)}</code></td><td>{e(value if value not in ([], None) else '-')}</td></tr>"
        for name, value in analysis.options.items()
    )
    return (
        '<section class="wrap" id="run"><h2>How it was read</h2><div class="grid two">'
        f'<div class="card"><h3>Extraction stages</h3><div class="stages">{stages}</div>'
        f'<p class="muted" style="margin-bottom:0">{e(reading(analysis))}; facts found by each stage.</p></div>'
        f'<div class="card"><h3>Run</h3><table><caption class="sr-only">Run</caption><tbody>'
        f"<tr><td>Validator</td><td>project_validator {e(analysis.validator)}</td></tr>"
        f"<tr><td>Checks</td><td>{e(summary(analysis.reports))}</td></tr>{options}"
        "</tbody></table></div></div></section>"
    )


SCRIPT = asset("report.js")


TOPBAR = (
    '<a class="skip-link" href="#results">Skip to results</a>'
    '<header class="topbar"><div class="wrap">'
    '<a class="brand" href="#overview"><span class="logo">pv</span>project_validator</a>'
    '<nav aria-label="Sections">{navigation}</nav>'
    '<button class="theme-toggle" type="button" aria-label="Theme: switch between light and dark">Theme</button>'
    "</div></header>"
)


def _notes(analysis: Analysis) -> str:
    """Every note (#686), each with its check and place and linked to its file; "" when there is none."""
    if not (notes := analysis.notes):
        return ""
    rows = [(e(note.label), detail(note.text, analysis.git)) for note in notes]
    return (
        f'<section class="wrap" id="notes"><h2>{e(NOTES_TITLE)}</h2>'
        f'<div class="card">{table(("Check", "Note"), rows, NOTES_TITLE)}</div></section>'
    )


def render(analysis: Analysis) -> str:
    """The HTML report of `analysis`, as one self-contained document: no clock or timings, so two runs of one commit
    give the same bytes (#613)."""
    sections = (_hero, _overview, _detected, _results, _matrix, _facts, _run, _notes)
    body = (
        "".join(section(analysis) for section in sections[:5]) + _losses(analysis.score) + _next_steps(analysis.score)
    )
    body += "".join(section(analysis) for section in sections[5:])
    # Only the sections this report has: one that could not be read has no matrix, losses or next steps.
    navigation = "".join(
        f'<a href="#{anchor}">{e(label)}</a>' for anchor, label in SECTIONS if f'id="{anchor}"' in body
    )
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{e(analysis.display_name)} · project_validator</title>\n"
        f"<style>\n{STYLESHEET}</style>\n<script>{THEME_SCRIPT}</script>\n</head>\n<body>\n"
        f"{TOPBAR.format(navigation=navigation)}\n<main>{body}</main>\n"
        f"<footer>Generated by project_validator {e(analysis.validator)}.</footer>\n"
        f"<script>{SCRIPT}</script>\n</body>\n</html>\n"
    )


__all__ = [
    "GLOSSARY",
    "SECTIONS",
    "bar",
    "bullets",
    "detail",
    "e",
    "losses_table",
    "pill",
    "render",
    "ring",
    "slot_place",
    "steps_table",
    "table",
    "term_anchor",
    "with_code",
]
