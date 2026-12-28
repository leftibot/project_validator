"""The TUI's app (see `project_validator.views.tui`), which needs textual: imported only when it is installed."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, Input, RichLog, Static, Tree
from textual.widgets.tree import TreeNode

from project_validator.analysis import Analysis, analyse
from project_validator.core import Check, Context, Progress, Status
from project_validator.views.common import (
    NOTES_TITLE,
    fact_kinds,
    grouped,
    is_skipped,
    language_views,
    unit_views,
    worst,
)
from project_validator.views.progress import STAGE_NAMES
from project_validator.views.tui import (
    detected,
    facts_page,
    help_page,
    language_page,
    losses_page,
    lost_entries,
    markup,
    next_steps,
    notes_page,
    overview,
    report_page,
    status_markup,
    step_entries,
    unit_label,
    unit_page,
)
from project_validator.words import counted, thousands


class NavTree(Tree[Any]):
    """The navigation tree with the usual arrow keys (upstream #389): Right expands or enters a node, Left collapses it
    or moves to its parent."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("right", "expand_or_enter", "Expand", show=False),
        Binding("left", "collapse_or_leave", "Collapse", show=False),
    ]

    def action_expand_or_enter(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if node.is_expanded and node.children:
            self.move_cursor(node.children[0])
        elif node.allow_expand:
            node.expand()

    def action_collapse_or_leave(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if node.is_expanded:
            node.collapse()
        elif node.parent is not None:
            self.move_cursor(node.parent)


_UNREAD = "project"  # the tree's label until the analysis names the project


class Pane(Static):
    """The page shown beside the tree: the app's one, so a query by its type finds it."""


def _add_views(root: TreeNode[Any], analysis: Analysis) -> None:
    """The branches by language and by unit, each marked with its worst status."""
    languages = root.add("By language", data=("detected", None))
    for view in language_views(analysis):
        mark = f"{status_markup(worst(result.status for result in view.results))} " if view.results else ""
        languages.add_leaf(
            f"{mark}{markup(view.language)} [dim]{markup(view.files)}[/]", data=("language", view.language)
        )
    found = unit_views(analysis)
    units = root.add(f"By unit [dim]{len(found)}[/]", data=("detected", None))
    for unit in found:
        mark = f"{status_markup(worst(result.status for result in unit.results))} " if unit.results else ""
        units.add_leaf(f"{mark}{markup(unit_label(unit))}", data=("unit", unit.unit))


def _add_results(results: TreeNode[Any], analysis: Analysis) -> None:
    """A branch per category of results, and one for the checks that do not apply."""
    for group in grouped(analysis.reports):
        branch = results.add(f"{group.category} [dim]{len(group.reports)}[/]", data=("overview", None))
        for report in group.reports:
            branch.add_leaf(
                f"{status_markup(report.result.status)} {markup(report.check.name)}", data=("report", report)
            )
    skipped = [report for report in analysis.reports if is_skipped(report)]
    if skipped:
        branch = results.add(f"Not applicable [dim]{len(skipped)}[/]", data=("overview", None))
        for report in skipped:
            branch.add_leaf(f"{status_markup(Status.SKIP)} {markup(report.check.name)}", data=("report", report))


def _add_jumps(branch: TreeNode[Any], entries: Sequence[tuple[str, str]], analysis: Analysis) -> None:
    """A leaf per entry (a next step or a losing slot) that shows its check when selected (#551 N9)."""
    reports = {report.check.name: report for report in analysis.reports}
    for label, check in entries:
        branch.add_leaf(label, data=("report", reports[check]))


class HelpScreen(ModalScreen[None]):
    """The key help (`?`), over the app until Escape closes it."""

    CSS = """
    HelpScreen { align: center middle; }
    #help { width: auto; height: auto; border: round $accent; padding: 1 2; background: $surface; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "dismiss", "Close the help"),
        Binding("question_mark", "dismiss", "Close the help", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static(help_page(), id="help")


class Validator(App[int]):
    """Analyses the project in a worker, logging each finished stage, then shows the analysis."""

    CSS = """
    #loading { height: 1fr; border: round $accent; padding: 1 2; }
    #main { height: 1fr; }
    #nav { width: 38; border-right: solid $panel; }
    #pane { padding: 1 2; }
    #search { display: none; }
    #search.shown { display: block; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", "Quit"),
        Binding("slash", "search", "Search the facts"),
        Binding("escape", "close_search", "Close the search", show=False),
        Binding("question_mark", "help", "Help"),
    ]
    TITLE = "project_validator"

    def __init__(self, context: Context, checks: Sequence[Check]) -> None:
        super().__init__()
        self.context, self.checks = context, checks
        self.analysis: Analysis | None = None
        self.kind: str | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield RichLog(id="loading", markup=True, wrap=True)
        with Horizontal(id="main"):
            yield NavTree(_UNREAD, id="nav")
            with VerticalScroll():
                yield Input(placeholder="Search the facts…", id="search")
                yield Pane(id="pane")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#main").display = False
        log = self.query_one(RichLog)
        log.write(f"[bold]Reading[/] {markup(self.context.project.root)}")
        self.run_worker(self._analyse, thread=True)

    def _analyse(self) -> None:
        def progress(event: Progress) -> None:
            self.call_from_thread(self._progress, event)

        found = analyse(self.context, self.checks, progress=progress)
        self.call_from_thread(self._show, found)

    def _progress(self, event: Progress) -> None:
        # Not mutated: `#loading` is the app's one RichLog, and the type only says so to the type checker.
        log = self.query_one(RichLog)
        if event.kind == "stage" and event.done:
            name = STAGE_NAMES.get(event.name, event.name)
            log.write(f"[green]✔[/] {markup(name)} [dim]{thousands(event.found, 'fact')}, {event.seconds:.2f} s[/]")
        elif event.kind == "check" and event.done and event.index == event.total:
            log.write(f"[green]✔[/] Ran {counted(event.total, 'check')}")

    def _show(self, analysis: Analysis) -> None:
        self.analysis = analysis
        self.sub_title = analysis.score.summary() if analysis.score else analysis.display_name
        self.query_one("#loading").display = False
        self.query_one("#main").display = True
        tree = self.query_one(NavTree)
        tree.root.set_label(analysis.display_name)
        tree.root.data = ("overview", None)
        tree.root.add_leaf("Overview", data=("overview", None))
        tree.root.add_leaf("What was detected", data=("detected", None))
        _add_results(tree.root.add("Results", data=("overview", None), expand=True), analysis)
        _add_views(tree.root, analysis)
        _add_jumps(tree.root.add("Where points are lost", data=("lost", None)), lost_entries(analysis), analysis)
        _add_jumps(tree.root.add("Next steps", data=("next", None)), step_entries(analysis), analysis)
        tree.root.add_leaf(f"{NOTES_TITLE} [dim]{len(analysis.notes)}[/]", data=("notes", None))
        facts = tree.root.add(f"Facts [dim]{len(analysis.facts.all):,}[/]", data=("facts", None))
        for kind, count in fact_kinds(analysis):
            facts.add_leaf(f"{markup(kind)} [dim]{count:,}[/]", data=("facts", kind))
        tree.root.expand()
        tree.focus()
        self._page("overview", None)

    def _page(self, page: str, value: Any) -> None:
        if self.analysis is None:
            return
        pane = self.query_one(Pane)
        search = self.query_one(Input)
        if page == "facts":
            self.kind = value
            pane.update(facts_page(self.analysis, value, search.value))
            return
        if page == "language":
            pane.update(language_page(self.analysis, value))
            return
        if page == "unit":
            pane.update(unit_page(self.analysis, value))
            return
        text = {
            "overview": overview,
            "detected": detected,
            "lost": losses_page,
            "next": next_steps,
            "notes": notes_page,
        }.get(page)
        pane.update(text(self.analysis) if text is not None else report_page(value))

    def on_tree_node_selected(self, event: Tree.NodeSelected[Any]) -> None:
        if event.node.data is not None:
            self._page(*event.node.data)

    def on_input_changed(self, event: Input.Changed) -> None:
        if self.analysis is not None:
            self.query_one(Pane).update(facts_page(self.analysis, self.kind, event.value))

    def action_search(self) -> None:
        search = self.query_one(Input)
        search.add_class("shown")
        search.focus()
        if self.analysis is not None:
            self.query_one(Pane).update(facts_page(self.analysis, self.kind, search.value))

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_close_search(self) -> None:
        search = self.query_one(Input)
        search.remove_class("shown")
        self.query_one(NavTree).focus()
