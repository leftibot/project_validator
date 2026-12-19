"""The console report, with rich (`pip install project_validator[pretty]`).

A header with the score, what was detected, results by category (one line per language), then the score's breakdown
and next steps. Unless `verbose`, skipped checks are only counted and long details are cut. Without rich
(`available()`), the CLI falls back to the plain text report.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any, TextIO

from project_validator.analysis import Analysis
from project_validator.core import Status
from project_validator.losses import NAMED_NOTE, NAMED_TITLE, named_entries
from project_validator.runner import Report
from project_validator.score import Score, floor_percent
from project_validator.views.common import (
    ABOUT_NOTE,
    ABOUT_TITLE,
    HOW_TO_READ_ON,
    SYMBOLS,
    Group,
    about_rows,
    branch_label,
    ci_summary,
    credit,
    dedupe,
    ecosystems,
    files_by_language,
    grouped,
    is_skipped,
    judged_places,
    place_label,
    reach_lines,
    reading,
    role_judgement,
    role_line,
    score_parts,
    summary,
    units,
    unrecognised,
)
from project_validator.words import counted, plain, thousands


class ConsoleError(Exception):
    pass


def _import_rich() -> dict[str, ModuleType] | None:
    try:
        return {
            name: importlib.import_module(f"rich.{name}")
            for name in ("console", "text", "table", "panel", "rule", "progress_bar", "padding", "box")
        }
    except ImportError:
        return None


_rich = _import_rich()

STYLES = {
    Status.PASS: "green",
    Status.WARN: "yellow",
    Status.FAIL: "red",
    Status.UNKNOWN: "magenta",
    Status.SKIP: "bright_black",
}
DETAILS_SHOWN = 3  # details shown per result before they are cut, unless verbose
NEXT_STEPS = 8
LOST_SLOTS = 3  # how many of a cause's slots the report names, unless --verbose
ACCENT = "cyan"
BOLD, DIM = "bold", "dim"


def available() -> bool:
    return _rich is not None


def score_style(percent: float) -> str:
    if percent >= 100:
        return "bold green"
    if percent >= 75:
        return "green"
    if percent >= 50:
        return "yellow"
    return "red"


class _Renderer:
    def __init__(self, rich: dict[str, ModuleType], console: Any, *, verbose: bool) -> None:
        self.rich, self.console, self.verbose = rich, console, verbose
        self.text = rich["text"].Text

    def print(self, *renderables: Any) -> None:
        self.console.print(*renderables)

    def status(self, status: Status) -> Any:
        """A status's symbol and word (`✘ FAIL`), like the HTML report's pill: never colour alone."""
        return self.text(f"{SYMBOLS[status]} {status}", style=f"bold {STYLES[status]}")

    def bar(self, percent: float, width: int = 30) -> Any:
        """A bar for `percent`: rich's in colour; without colour, █ and ░ blocks, told apart by shape."""
        if self.console.no_color or self.console.color_system is None:
            filled = round(max(0.0, min(percent, 100.0)) * width / 100)
            return self.text("█" * filled + "░" * (width - filled))
        return self.rich["progress_bar"].ProgressBar(
            total=100, completed=min(percent, 100.0), width=width, complete_style=score_style(percent)
        )

    # --- the sections

    def header(self, analysis: Analysis) -> None:
        title = self.text.assemble(("project_validator ", "bold"), (analysis.validator, "dim"))
        top = self.text.assemble((analysis.display_name, f"bold {ACCENT}"))
        if analysis.git.commit:
            top.append(f"  {branch_label(analysis.git)} @ {analysis.git.commit[:10]}", style="dim")
        body: list[Any] = [top]
        if analysis.score is not None:
            body.append(self._score_line(analysis.score))
        body.append(self.text(summary(analysis.reports), style="dim"))
        body.append(self.text(plain(HOW_TO_READ_ON), style="dim"))
        group = self.rich["console"].Group(*body)
        self.print(self.rich["panel"].Panel(group, title=title, title_align="left", border_style=ACCENT))

    def _score_line(self, scored: Score) -> Any:
        # Not mutated: rich pads no edge of a grid, so the padding above and below its one row never shows.
        above_and_below = 0  # pragma: no mutate
        table = self.rich["table"].Table.grid(padding=(above_and_below, 2))
        line = self.text.assemble((f"{floor_percent(scored.percent)}%", f"{BOLD} {score_style(scored.percent)}"))
        gates = scored.in_place()
        if scored.extra:
            gates += f", +{credit(scored.extra)} extra credit"
        table.add_row(line, self.bar(scored.percent), self.text(gates, style=DIM))
        return table

    def table(self, *columns: str) -> Any:
        found = self.rich["table"].Table(box=self.rich["box"].SIMPLE_HEAD, show_edge=False, pad_edge=False)
        for column in columns:
            found.add_column(column)
        return found

    def detected(self, analysis: Analysis) -> None:
        self.print(self.rich["rule"].Rule("[bold]What was detected", align="left", style=ACCENT))
        if analysis.structure is None:
            failed = f"{BOLD} {STYLES[Status.FAIL]}"
            self.print(self.text(f"The project could not be read: {analysis.error}", style=failed))
            return
        languages = self.table("Language or format", "Recognised by")
        for label, signals in ecosystems(analysis):
            languages.add_row(self.text(label, style=f"bold {ACCENT}"), signals)
        self.print(languages)
        files = self.table("Language or format", "Files", "Where")
        for name, count, where in files_by_language(analysis):
            files.add_row(self.text(name, style=f"bold {ACCENT}"), count, where)
        self.print(files)
        if reached := reach_lines(analysis):
            table = self.table("Language or format", "What the tools reach")
            for where, folders in reached:
                table.add_row(self.text(where, style=f"bold {ACCENT}"), folders)
            self.print(table)
        found = self.table("Unit", "Role", "Built with", "Languages and formats")
        for directory, role, systems, names in units(analysis):
            found.add_row(directory if directory != "." else ". (the root)", role, systems, names)
        self.print(found)
        self.print(self.facts(analysis))
        if self.verbose:
            for stage in analysis.stages:
                self.print(self.text(f"    {stage.name}: {thousands(stage.found, 'fact')}", style=DIM))
        self.print()

    def about(self, analysis: Analysis) -> None:
        """What is shown of the project but not judged."""
        if not (rows := about_rows(analysis)):
            return
        title = f"[bold]{ABOUT_TITLE}[/]  [dim]{ABOUT_NOTE}[/]"
        self.print(self.rich["rule"].Rule(title, align="left", style=ACCENT))
        grid = self.rich["table"].Table.grid(padding=(0, 2))
        grid.add_column(no_wrap=True, style="bold")
        grid.add_column(ratio=1)
        for label, text in rows:
            grid.add_row(label, text)
        self.print(grid)
        self.print()

    def facts(self, analysis: Analysis) -> Any:
        """Each role's code and how it is judged, what was not recognised, the CI and how much was read."""
        grid = self.rich["table"].Table.grid(padding=(0, 2))
        grid.add_column(no_wrap=True, style="bold")
        grid.add_column(ratio=1)
        for found in analysis.roles:
            style = "yellow" if found.suggestion else "dim"
            label, _, where = role_line(found).partition(": ")
            grid.add_row(f"Code: {label}", self.text.assemble(where, "\n", (role_judgement(found), style)))
        if missing := unrecognised(analysis):
            grid.add_row("Not recognised", self.text(missing, style="dim"))
        grid.add_row("CI", ci_summary(analysis))
        grid.add_row("Read", reading(analysis))
        return grid

    def group(self, found: Group) -> None:
        counts = found.counts
        tally = "  ".join(f"{SYMBOLS[status]} {counts[status]}" for status in SYMBOLS if counts[status])
        self.print(self.rich["rule"].Rule(f"[bold]{found.category}[/]  [dim]{tally}[/]", align="left", style=ACCENT))
        for report in found.reports:
            self.report(report)
        self.print()

    def indented(self, renderable: Any, depth: int) -> Any:
        """`renderable` indented by `depth` steps, wrapping across the rest of the width."""
        return self.rich["padding"].Padding(renderable, (0, 0, 0, 2 + 4 * depth), expand=False)

    def report(self, report: Report) -> None:
        """A report's status, check and message, details below; judged in several places, each place on its own line
        with its message and details below, so they wrap across the full width (upstream #549)."""
        places = judged_places(report)
        head = self.text.assemble(self.status(report.result.status), " ", (report.check.name, "bold"))
        if len(places) <= 1:
            result = places[0].result if places else report.result
            self.print(self.indented(self.text.assemble(head, "  ", result.message), 0))
            if details := self.details(result.details):
                self.print(self.indented(details, 1))
            return
        self.print(self.indented(head, 0))
        for place in places:
            label = self.text.assemble(self.status(place.result.status), " ", (place_label(place), ACCENT))
            self.print(self.indented(label, 1))
            self.print(self.indented(self.with_details(place.result.message, place.result.details), 2))

    def with_details(self, message: str, details: tuple[str, ...]) -> Any:
        """The message, then its details (see `details`)."""
        text = self.text(message)
        if found := self.details(details):
            text.append("\n")
            text.append_text(found)
        return text

    def details(self, details: tuple[str, ...]) -> Any:
        """The details, deduplicated, cut unless verbose, and dimmed; None when there are none."""
        lines = dedupe(details)
        shown = lines if self.verbose else lines[:DETAILS_SHOWN]
        text = self.text("\n".join(plain(detail) for detail in shown), style="dim")
        if hidden := len(lines) - len(shown):
            text.append(f"\n… {hidden} more (--verbose shows them)", style="dim italic")
        return text if lines else None

    def skipped(self, reports: tuple[Report, ...]) -> None:
        found = [report for report in reports if is_skipped(report)]
        if not found:
            return
        if self.verbose:
            self.print(self.rich["rule"].Rule("[bold]Not applicable", align="left", style=STYLES[Status.SKIP]))
            for report in found:
                said = f"  {SYMBOLS[Status.SKIP]} {Status.SKIP} {report.check.name}: {report.result.message}"
                self.print(self.text(said, DIM))
        else:
            names = ", ".join(report.check.name for report in found)
            do = "does" if len(found) == 1 else "do"
            said = f"{counted(len(found), 'check')} {do} not apply here: {names} (--verbose says why)"
            self.print(self.text(said, DIM))
        self.print()

    def score(self, scored: Score) -> None:
        self.print(self.rich["rule"].Rule("[bold]Score", align="left", style=ACCENT))
        self.print(self._score_line(scored))
        self.print(self.text(scored.summary(), style=DIM))
        parts = score_parts(scored)
        for heading, rows in parts:
            if len(parts) > 1:
                self.print(self.text(f"By {heading}", style=BOLD))
            breakdown = self.rich["table"].Table.grid(padding=(0, 4))
            for name, percent, filled, slots in rows:
                breakdown.add_row(
                    self.text(name, style=ACCENT),
                    self.bar(percent, 20),
                    self.text(f"{floor_percent(percent)}%", style=score_style(percent)),
                    self.text(f"{filled:g} of {slots:g} {'slot' if slots == 1 else 'slots'}", style=DIM),
                )
            self.print(breakdown)
        if scored.losses():
            self.losses(scored)
        if named := named_entries(scored.scope):
            self.print()
            self.print(self.text.assemble((NAMED_TITLE, BOLD), (f"  {NAMED_NOTE}", DIM)))
            for entry in named:
                self.print(self.text(f"  {entry}"))
        if scored.next_steps:
            self.next_steps(scored)

    def losses(self, scored: Score) -> None:
        """Where the score loses points: each cause, its fix, and the slots that cost the most."""
        self.print()
        self.print(self.text("Where points are lost", style="bold"))
        rows = self.rich["table"].Table.grid(padding=(0, 2))
        rows.add_column(no_wrap=True, justify="right")
        rows.add_column(ratio=1)
        for each in scored.losses():
            shown = each.slots[: None if self.verbose else LOST_SLOTS]
            body = self.text.assemble((each.title, "bold"), ("\n" + plain(each.correct), "dim"))
            for lost in shown:
                body.append("\n" + lost.describe())
            if len(each.slots) > len(shown):
                body.append(f"\n… {len(each.slots) - len(shown)} more (--verbose)", style="dim italic")
            rows.add_row(self.text(f"-{each.points:.1f}", style="bold red"), body)
        self.print(rows)

    def next_steps(self, scored: Score) -> None:
        # rich reads style names in any case, so upper-casing these would change nothing.
        bold, dim, gain, more = "bold", "dim", "bold green", "dim italic"  # pragma: no mutate
        self.print()
        self.print(self.text("Next steps", style=bold))
        steps = self.rich["table"].Table.grid(padding=(0, 2))
        steps.add_column(no_wrap=True, justify="right")
        steps.add_column()
        for step in scored.next_steps[: None if self.verbose else NEXT_STEPS]:
            head = self.text.assemble((step.gate, bold))
            if step.where:
                head.append(f"  {step.where}", style=ACCENT)
            head.append("\n" + plain(step.todo), style=dim)
            steps.add_row(self.text(f"+{step.points:.1f}", style=gain), head)
        self.print(steps)
        if not self.verbose and len(scored.next_steps) > NEXT_STEPS:
            self.print(self.text(f"… {len(scored.next_steps) - NEXT_STEPS} more (--verbose)", more))


def render(analysis: Analysis, stream: TextIO, *, verbose: bool = False, width: int | None = None) -> None:
    """Print the console report of `analysis` to `stream`."""
    if _rich is None:
        raise ConsoleError("rich is not available")
    console = _rich["console"].Console(file=stream, force_terminal=True, soft_wrap=False, highlight=False, width=width)
    renderer = _Renderer(_rich, console, verbose=verbose)
    renderer.header(analysis)
    renderer.detected(analysis)
    renderer.about(analysis)
    for found in grouped(analysis.reports):
        renderer.group(found)
    renderer.skipped(analysis.reports)
    if analysis.score is not None:
        renderer.score(analysis.score)


__all__ = ["ConsoleError", "available", "render"]
