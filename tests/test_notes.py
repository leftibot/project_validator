"""Notes (upstream #686): every observation that changes no status and no score, listed at the end of each report with
its check and unit."""

from __future__ import annotations

import json
import unittest

from project_validator.analysis import Analysis, analyse
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.type_checking import type_checking
from project_validator.notes import Note
from project_validator.views import html, text
from tests.support import github_job, make_context, requires_rich, temp_project
from tests.test_cli import run_cli

FILES = {
    "CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(app CXX)\nadd_executable(app main.cpp)\n",
    "main.cpp": "int main() {}\n",
    "Jenkinsfile": "pipeline { agent any }\n",
    **github_job("ubuntu-latest", "cmake -S . -B build", "cmake --build build"),
}
HEURISTIC = "Jenkinsfile: Jenkins is scanned heuristically"


def _analysis() -> Analysis:
    with temp_project(FILES) as root:
        return analyse(make_context(root), (platform_matrix, type_checking), scored=False)


class NotesTests(unittest.TestCase):
    def test_a_note_leaves_the_details_for_the_notes(self) -> None:
        analysis = _analysis()
        [matrix] = [report for report in analysis.reports if report.check.name == "platform-matrix"]
        self.assertNotIn(HEURISTIC, matrix.result.details)
        self.assertIn(Note(check="platform-matrix", ecosystem="C++", unit=".", text=HEURISTIC), analysis.notes)

    def test_a_skipped_check_s_reason_is_a_note(self) -> None:
        self.assertIn(Note(check="type-checking", text="not applicable to C++"), _analysis().notes)

    def test_what_the_project_could_also_use_is_a_note_not_about_it(self) -> None:
        analysis = _analysis()
        self.assertNotIn("You could also use", {detail.group for detail in analysis.about})
        [suggested] = [
            note for note in analysis.notes if note.text.startswith("You could also use (commit message lint)")
        ]
        self.assertEqual((suggested.check, suggested.label), ("", ""))
        self.assertEqual(suggested.describe(), suggested.text)

    def test_each_report_ends_with_the_notes(self) -> None:
        analysis = _analysis()
        shown = text.render(analysis).splitlines()
        notes = shown.index("Notes:")
        self.assertIn(f"  - platform-matrix (C++, .): {HEURISTIC}", shown[notes:])
        self.assertIn("  - type-checking: not applicable to C++", shown[notes:])
        self.assertIn(
            f"<td>platform-matrix (C++, .)</td><td>{HEURISTIC}", html.render(analysis).partition('id="notes"')[2]
        )

    def test_the_json_and_markdown_list_them(self) -> None:
        with temp_project(FILES) as root:
            _, out, _ = run_cli(str(root), "--format", "json", "--only", "platform-matrix", "--only", "type-checking")
            _, markdown, _ = run_cli(
                str(root), "--format", "markdown", "--only", "platform-matrix", "--only", "type-checking"
            )
        found = json.loads(out)["notes"]
        self.assertIn(
            {
                "check": "platform-matrix",
                "ecosystem": "C++",
                "unit": ".",
                "text": HEURISTIC,
                "file": "Jenkinsfile",
                "line": None,
            },
            found,
        )
        self.assertIn(f"- platform-matrix (C++, .): {HEURISTIC}", markdown.partition("**Notes**")[2])


class MarkdownTests(unittest.TestCase):
    def test_the_grid_links_the_run_then_each_section_is_a_list(self) -> None:
        """#686: the grid links where the GitHub run is, the commit the analysis's own; each section's lines a list."""
        from unittest import mock

        from project_validator.cli import _markdown
        from project_validator.grid import render_grid, where_from

        analysis = _analysis()
        environment = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7"}
        with (
            mock.patch.dict("os.environ", environment, clear=True),
            mock.patch("project_validator.views.text.about_lines", return_value=["About:", "  - a - b"]),
            mock.patch("project_validator.views.text.notes_lines", return_value=["Notes:", "  - n:"]),
        ):
            shown = _markdown(analysis, scored=False)
        where = where_from(environment, analysis.git)
        self.assertIsNotNone(where.run)
        grid = render_grid(list(analysis.reports), scored=None, where=where)
        self.assertEqual(shown, f"{grid}\n**About**\n\n- a - b\n\n**Notes**\n\n- n:\n")


class ViewsEndWithNotesTests(unittest.TestCase):
    """#686: each view ends with the notes, and says so when there are none."""

    def test_the_text_report_puts_a_blank_line_between_its_parts(self) -> None:
        from unittest import mock

        from project_validator.views.common import HOW_TO_READ_ON, summary
        from project_validator.words import plain

        with temp_project(FILES) as root:
            analysis = analyse(make_context(root), (platform_matrix, type_checking), scored=True)
        with mock.patch("project_validator.views.text.about_lines", return_value=["About:", "  - a"]):
            shown = text.render(analysis, scored=True)
        reports = text.report_lines(list(analysis.reports))
        assert analysis.score is not None  # noqa: S101 - scored above
        parts = [*text.detected_lines(analysis), "", "About:", "  - a", "", *reports, "", summary(analysis.reports)]
        tail = [plain(HOW_TO_READ_ON), "", *text.score_lines(analysis.score), "", *text.notes_lines(analysis)]
        self.assertEqual(shown, "\n".join([*parts, *tail]))

    def test_the_html_report_links_and_ends_with_its_notes(self) -> None:
        from project_validator.views.html import _facts, _notes, _run, detail, e, table

        analysis = _analysis()
        page = html.render(analysis)
        rows = [(e(note.label), detail(note.text, analysis.git)) for note in analysis.notes]
        listed = table(("Check", "Note"), rows, "Notes")
        notes = f'<section class="wrap" id="notes"><h2>Notes</h2><div class="card">{listed}</div></section>'
        self.assertEqual(_notes(analysis), notes)
        self.assertIn(f"{_facts(analysis)}{_run(analysis)}{notes}</main>", page)
        self.assertIn('<a href="#run">Run</a><a href="#notes">Notes</a>', page)
        self.assertIn('<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>', page)
        self.assertIn(f"<footer>Generated by project_validator {e(analysis.validator)}.</footer>", page)

    def test_without_notes_a_view_says_so_or_shows_nothing(self) -> None:
        from unittest import mock

        from project_validator.views.html import _notes
        from project_validator.views.tui import notes_page

        analysis = _analysis()
        self.assertEqual(
            notes_page(analysis),
            "\n".join(["[bold]Notes[/]", "", *(f"- {note.describe()}" for note in analysis.notes)]),
        )
        with mock.patch.object(Analysis, "notes", new_callable=mock.PropertyMock, return_value=()):
            self.assertEqual((_notes(analysis), notes_page(analysis)), ("", "No notes."))
            self.assertEqual(text.notes_lines(analysis), [])

    @requires_rich
    def test_the_console_report_highlights_nothing_of_its_own(self) -> None:
        import io
        from unittest import mock

        from project_validator.views import console

        stream = io.StringIO()
        console.render(_analysis(), stream, width=200)
        self.assertIn("\x1b[2m✘ 1\x1b[0m", stream.getvalue())
        with (
            mock.patch.object(console, "_rich", None),
            self.assertRaisesRegex(console.ConsoleError, "^rich is not available$"),
        ):
            console.render(_analysis(), io.StringIO())
