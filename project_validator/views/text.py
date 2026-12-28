"""The plain text report for CI logs: what was detected, one greppable `[STATUS] check: message` line per check with
its details indented, the totals, and the score with `--score`.
"""

from __future__ import annotations

from project_validator.analysis import Analysis
from project_validator.losses import NAMED_NOTE, NAMED_TITLE, named_entries
from project_validator.runner import Report
from project_validator.score import Score, floor_percent
from project_validator.views.common import (
    ABOUT_NOTE,
    ABOUT_TITLE,
    HOW_TO_READ_ON,
    NOTES_TITLE,
    about_rows,
    ci_summary,
    dedupe,
    ecosystems,
    files_by_language,
    partly_read,
    reach_lines,
    reading,
    role_judgement,
    role_line,
    score_parts,
    summary,
    units,
    unrecognised,
)
from project_validator.words import folder, plain

NEXT_STEPS = 5  # how many next steps the report lists
LOST_SLOTS = 3  # how many of a cause's slots the report names


def detected_lines(analysis: Analysis) -> list[str]:
    """What was detected, and how it was read."""
    if analysis.structure is None:
        return [f"Detected: nothing, the project could not be read: {analysis.error}"]
    lines = ["Detected:"]
    lines += [f"  {label}: {signals}" for label, signals in ecosystems(analysis)] or ["  no recognised language"]
    lines += [f"  Where: {name}: {count} in {where}" for name, count, where in files_by_language(analysis)]
    lines += [f"  Reached: {where}: {reached}" for where, reached in reach_lines(analysis)]
    for directory, role, systems, names in units(analysis):
        lines.append(f"  Unit {folder(directory, slash=False)} ({role}): built with {systems}; {names}")
    lines += [f"  Code of {role_line(summary_)}: {role_judgement(summary_)}" for summary_ in analysis.roles]
    if found := unrecognised(analysis):
        lines.append(f"  Not recognised: {found}")
    lines.append(f"  CI: {ci_summary(analysis)}")
    lines.append(f"  Read: {reading(analysis)}")
    lines += [f"  Read in part: {found}" for found in partly_read(analysis)]
    return lines


def about_lines(analysis: Analysis) -> list[str]:
    """What is shown of the project without being judged; nothing when there is none."""
    rows = about_rows(analysis)
    return [f"{ABOUT_TITLE} ({ABOUT_NOTE}):", *(f"  {label}: {text}" for label, text in rows)] if rows else []


def notes_lines(analysis: Analysis) -> list[str]:
    """Every note (#686), each with its check and place; nothing when there is none."""
    notes = analysis.notes
    return [f"{NOTES_TITLE}:", *(f"  - {plain(note.describe())}" for note in notes)] if notes else []


def report_lines(reports: list[Report]) -> list[str]:
    lines: list[str] = []
    for report in reports:
        lines.append(f"[{report.result.status}] {report.check.name}: {report.result.message}")
        lines.extend(f"    {plain(detail)}" for detail in dedupe(report.result.details))
    return lines


def score_lines(scored: Score, *, steps: int = NEXT_STEPS) -> list[str]:
    lines = [f"Score: {scored.summary()}"]
    for heading, rows in score_parts(scored)[1:]:
        lines.append(f"By {heading}:")
        lines.extend(
            f"  - {name}: {floor_percent(percent)}% ({filled:g} of {slots:g} {'slot' if slots == 1 else 'slots'})"
            for name, percent, filled, slots in rows
        )
    if losses := scored.losses():
        lines.append("Where points are lost:")
        for each in losses:
            lines.append(f"  - {plain(each.describe())}")
            lines.extend(f"      - {lost.describe()}" for lost in each.slots[:LOST_SLOTS])
            if len(each.slots) > LOST_SLOTS:
                lines.append(f"      - and {len(each.slots) - LOST_SLOTS} more")
    if named := named_entries(scored.scope):
        lines.append(f"{NAMED_TITLE} ({NAMED_NOTE}):")
        lines.extend(f"  - {entry}" for entry in named)
    if scored.next_steps:
        lines.append("Next steps:")
        lines.extend(f"  - {plain(step.describe())}" for step in scored.next_steps[:steps])
    return lines


def render(analysis: Analysis, *, scored: bool = False) -> str:
    """The report: what was detected, each check, the totals, and the score when `scored`."""
    about = about_lines(analysis)
    lines = detected_lines(analysis)
    if about:
        lines += ["", *about]
    lines += ["", *report_lines(list(analysis.reports)), "", summary(analysis.reports), plain(HOW_TO_READ_ON)]
    if scored and analysis.score is not None:
        lines += ["", *score_lines(analysis.score)]
    if notes := notes_lines(analysis):
        lines += ["", *notes]
    return "\n".join(lines)


__all__ = ["NEXT_STEPS", "about_lines", "detected_lines", "notes_lines", "render", "report_lines", "score_lines"]
