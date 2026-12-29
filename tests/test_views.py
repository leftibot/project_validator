"""The views of an analysis: plain text, console, HTML report, progress, and TUI.

Each shows what was detected, how the project was read, every result, and the score."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import json
import re
import tempfile
import unittest
from collections.abc import AsyncIterator, Iterator
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

from emptyproof.addresses import check_id
from emptyproof.analysis import Analysis, Git, Stage, analyse
from emptyproof.cli import EXIT_FAILURE, EXIT_USAGE
from emptyproof.core import Check, ExtractionError, Placed, Progress, Result, Status
from emptyproof.facts import Origin
from emptyproof.facts.jobs import Job
from emptyproof.plugins import discover
from emptyproof.runner import Report
from emptyproof.score import Score, score
from emptyproof.views import common, html, text, tui
from emptyproof.views import console as console_view
from emptyproof.views.common import NOTES_TITLE, LanguageResult, LanguageView, UnitView, language_views
from emptyproof.views.progress import ProgressView
from emptyproof.words import plain
from tests.support import FIXTURES, checks_named, json_output, make_context, requires_rich, temp_project
from tests.test_cli import run_cli
from tests.test_navigation import GIT
from tests.test_score import FAIL, PASS, each_kind_of_step, place, project_wide, scored
from tests.test_score import report as gate

requires_textual = unittest.skipUnless(tui.available(), "textual is not installed")

MIXED = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "",
    "tests/test_main.cpp": "",
    "scripts/release.py": "",
    "third_party/lib/lib.c": "",
    "README.md": "<script>alert('readme')</script>",
}


TESTS_RUN = Check(name="tests-run", description="", run=lambda _: Result.passed(""))


def _units_score(**units: Status) -> Score:
    """The score of tests-run in C++ in each of `units` (unit -> status), and of a project-wide licence."""
    places = tuple(
        Placed(ecosystem="C++", unit=unit, result=Result(status=status, message="")) for unit, status in units.items()
    )
    tests_run = Report(check=TESTS_RUN, result=Result(status=Status.FAIL, message="", places=places))
    return score([tests_run, Report(check=dataclasses.replace(TESTS_RUN, name="ci-present"), result=Result.passed(""))])


def _one_slot_score() -> Score:
    """The score of a gate of weight one in C++ in two units, failing in `app`: each unit has one slot."""
    places = tuple(
        Placed(ecosystem="C++", unit=unit, result=Result(status=status, message=""))
        for unit, status in (("app", Status.FAIL), ("lib", Status.PASS))
    )
    gate = dataclasses.replace(TESTS_RUN, name="gate")
    return score([Report(check=gate, result=Result(status=Status.FAIL, message="", places=places))])


def _units_analysis() -> Analysis:
    """The analysis of MIXED, scored as if its C++ were in two units: lib, which passes its tests, and app."""
    return dataclasses.replace(_analysis(), score=_units_score(lib=Status.PASS, app=Status.FAIL))


def _detected_analysis() -> Analysis:
    """MIXED with a unit of its own (web), a tool CI runs on some of the code, CI jobs of two toolchains, of none and of
    no known OS, and stages that found one fact and 1,500: every part of what the views say was detected."""
    build = [
        {"uses": "actions/setup-python@v5", "with": {"python-version": "3.13"}},
        {"run": "CXX=clang++ cmake -B b && cmake --build b"},
        {"run": "clang-format --dry-run --Werror src/main.cpp"},
    ]
    jobs = {
        "build": {"runs-on": "ubuntu-latest", "steps": build},
        "docs": {"runs-on": "self-hosted", "steps": [{"run": "make docs"}]},
    }
    workflow = {".github/workflows/ci.yml": json.dumps({"on": "push", "jobs": jobs})}
    found = _analysis({**MIXED, "web/package.json": '{"name": "web"}', "web/index.js": "", **workflow})
    structure = found.structure or unittest.TestCase().fail("not read")
    made_up = Job(origin=Origin(path="ci"), job="made up", name="made up", os="", compilers=frozenset())
    return dataclasses.replace(
        found,
        stages=(Stage(name="one", seconds=0.5, found=1), Stage(name="the CI jobs", seconds=0.5, found=1500)),
        structure=dataclasses.replace(structure, ci_jobs=(*structure.ci_jobs, made_up)),
    )


def _named_analysis() -> Analysis:
    """MIXED scored with nothing lost and code named apart."""
    scored = dataclasses.replace(_units_score(lib=Status.PASS), scope={"auxiliary": {"tools": "a generator"}})
    return dataclasses.replace(_analysis(), score=scored)


def _analysis(files: dict[str, str] | None = None, *, fixture: str | None = None) -> Analysis:
    if fixture is not None:
        return analyse(make_context(FIXTURES / fixture), discover().checks)
    with temp_project(files or MIXED) as root:
        return analyse(make_context(root), discover().checks)


def _at(ecosystem: str, unit: str, *auxiliary: str) -> Placed:
    """A failing place, of auxiliary code when `auxiliary` names it."""
    return Placed(ecosystem=ecosystem, unit=unit, result=Result.failed("x"), auxiliary=auxiliary)


def _matrix(analysis: Analysis, *places: Placed) -> str:
    """The HTML matrix of one check, lint, at `places`."""
    lint = Report(
        check=dataclasses.replace(TESTS_RUN, name="lint"),
        result=Result(status=Status.FAIL, message="x", places=places),
    )
    document = html.render(dataclasses.replace(analysis, reports=(lint,), score=None))
    return document.split('id="matrix"', 1)[1].split("</section>", 1)[0]


def _heads(matrix: str) -> list[str]:
    """The matrix's column headings."""
    return re.findall(r'<th scope="col" class="col"><span>([^<]*)</span>', matrix)


# The places of a check with tools in one place and auxiliary code in another (#934).
PLACES_LINT = (
    '<div class="places"><div class="table-wrap"><table><caption class="sr-only">lint, by place</caption>'
    '<thead><tr><th scope="col">Where</th><th scope="col">Status</th><th scope="col">Result</th><th scope'
    '="col">Tools</th></tr></thead><tbody><tr id="check-lint--cpp--root"><td>C++</td><td><span class="pil'
    'l s-FAIL">✘ FAIL</span></td><td>a &amp; b</td><td><span class="tools"><span class="tool">clang-tidy<'
    '/span><span class="tool">cppcheck</span></span></td></tr><tr id="check-lint--cpp--root--auxiliary"><'
    'td>C++ (auxiliary: scripts)</td><td><span class="pill s-PASS">✔ PASS</span></td><td>fine</td><td><sp'
    'an class="muted">-</span></td></tr></tbody></table></div>'
)
MATRIX = (
    '<section class="wrap" id="matrix"><h2>Matrix</h2><div class="card table-wrap matrix-wrap" tabin'
    'dex="0"><table class="matrix"><caption class="sr-only">Each check\'s result in each language and'
    ' unit</caption><thead><tr><th scope="col">Check</th><th scope="col" class="col"><span>C++</span'
    '></th><th scope="col" class="col"><span>C++ (auxiliary)</span></th></tr></thead><tbody><tr><th '
    'scope="row" class="row"><a href="#check-lint">lint</a></th><td class="cell s-FAIL"><a href="#ch'
    'eck-lint--cpp--root" title="lint, C++: FAIL: a &amp; b" aria-label="lint, C++: FAIL: a &amp; b"'
    '>✘</a></td><td class="cell s-PASS"><a href="#check-lint--cpp--root--auxiliary" title="lint, C++'
    ' (auxiliary: scripts): PASS: fine" aria-label="lint, C++ (auxiliary: scripts): PASS: fine">✔</a'
    '></td></tr><tr><th scope="row" class="row"><a href="#check-tidy">tidy</a></th><td class="cell s'
    '-FAIL"><a href="#check-tidy--cpp--root" title="tidy, C++: FAIL: a &amp; b" aria-label="tidy, C+'
    '+: FAIL: a &amp; b">✘</a></td><td class="none"><span aria-hidden="true">·</span><span class="sr'
    '-only">not judged</span></td></tr></tbody></table></div></section>'
)


class _Tags(HTMLParser):
    """The tags of an HTML document, and the external resources it loads."""

    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.external: list[str] = []
        self.open: list[str] = []
        self.unbalanced: list[str] = []

    VOID = frozenset({"meta", "link", "br", "input", "img", "circle", "hr"})

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if found.get("id"):
            self.ids.add(str(found["id"]))
        for name in ("src", "href"):
            value = found.get(name) or ""
            if tag in ("script", "link", "img") and value.startswith(("http:", "https:", "//")):
                self.external.append(value)
        if tag not in self.VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.VOID:
            return
        if self.open and self.open[-1] == tag:
            self.open.pop()
        else:
            self.unbalanced.append(tag)


class CommonTests(unittest.TestCase):
    def test_a_unit_is_named_as_the_views_show_it(self) -> None:
        """`the root`, `tools`, `tests (tests only)`; "" for the whole project (#914)."""
        for unit, auxiliary, said in (
            ("", (), ""),
            (".", (), "the root"),
            ("tools", (), "tools"),
            ("tests", ("only in tests code",), "tests (tests only)"),
        ):
            with self.subTest(unit=unit, auxiliary=auxiliary):
                placed = Placed(ecosystem="Python", unit=unit, result=Result.passed("ok"), auxiliary=auxiliary)
                self.assertEqual(common.unit_name(placed), said)

    def test_the_score_is_broken_down_by_language_and_by_unit_when_there_are_several(self) -> None:
        units = _units_score(lib=Status.PASS, app=Status.FAIL)
        rounded = {
            heading: [(name, round(percent), filled, slots) for name, percent, filled, slots in rows]
            for heading, rows in common.score_parts(units)
        }
        self.assertEqual(
            rounded,
            {
                "language": [("the whole project", 100, 2, 2), ("C++", 50, 2, 4)],  # each slot weighs 2: `PRIORITY`
                "unit": [("the whole project", 100, 2, 2), ("app", 0, 0, 2), ("lib", 100, 2, 2)],
            },
        )
        root = _units_score(**{".": Status.PASS, "lib": Status.PASS})
        self.assertIn((". (the root)", 100.0, 2.0, 2.0), dict(common.score_parts(root))["unit"])
        self.assertEqual([heading for heading, _ in common.score_parts(score([]))], ["language"])

    def test_a_place_is_named_by_language_unit_and_what_named_it_auxiliary(self) -> None:
        from emptyproof.core import Placed

        self.assertEqual(common.place_label(Placed(ecosystem="C++", unit=".", result=Result.passed(""))), "C++")
        place = Placed(ecosystem="Python", unit="tools", result=Result.passed(""), auxiliary=("tooling",))
        self.assertEqual(common.place_label(place), "Python in tools (auxiliary: tooling)")

    def test_the_checks_are_grouped_by_category_worst_first_without_the_skipped(self) -> None:
        groups = common.grouped(_analysis().reports)
        self.assertEqual([group.category for group in groups][:2], ["Build", "Tests"])
        for group in groups:
            statuses = [common.STATUS_ORDER.index(report.result.status) for report in group.reports]
            self.assertEqual(statuses, sorted(statuses))
            self.assertNotIn(Status.SKIP, {report.result.status for report in group.reports})

    def test_extra_credit_is_shown_in_tenths_below_a_point(self) -> None:
        self.assertEqual((common.credit(0.42), common.credit(3.9)), ("0.4", "3"))

    def test_a_detached_checkout_says_so(self) -> None:
        from emptyproof.analysis import Git

        self.assertEqual(common.branch_label(Git(branch="HEAD")), "detached")
        self.assertEqual(common.branch_label(Git(branch="main")), "main")

    def test_a_project_that_could_not_be_read_has_no_languages_or_units(self) -> None:
        unread = dataclasses.replace(_analysis(), structure=None)
        self.assertEqual((common.ecosystems(unread), common.units(unread)), ([], []))

    def test_what_git_ignores_is_said_to_be_left_out(self) -> None:
        """Files git ignores are not read; the report says how many were left out, if any (#316)."""
        self.assertNotIn("ignore", common.reading(_analysis()))
        left_out = dataclasses.replace(_analysis(), ignored=("generated/", "debug.log"))
        self.assertRegex(common.reading(left_out), r"\d facts; 2 paths git ignores left out$")

    def test_the_facts_read_are_counted(self) -> None:
        from emptyproof.facts import Facts, Origin, PartlyRead

        noted = PartlyRead(origin=Origin(path="ci.sh"), subject="a command", reason="No closing quotation")
        said = [common.reading(dataclasses.replace(_analysis(), facts=Facts((noted,) * n))) for n in (1, 1000)]
        self.assertEqual(said[0], "1 fact; 1 place read only in part")
        self.assertTrue(said[1].startswith("1,000 facts; "), said[1])

    def test_what_was_read_only_in_part_is_said_and_listed(self) -> None:
        """A script the parser follows only in part is noted where the report says what was read, not judged."""
        from emptyproof.facts import Facts, Origin, PartlyRead

        noted = PartlyRead(origin=Origin(path="ci.sh"), subject="the command 'echo \"x'", reason="No closing quotation")
        analysis = _analysis()
        analysis = dataclasses.replace(analysis, facts=Facts((*analysis.facts, noted)))
        self.assertRegex(common.reading(analysis), r"\d facts; 1 place read only in part$")
        self.assertIn(
            "  Read in part: the command 'echo \"x': No closing quotation (ci.sh)", text.detected_lines(analysis)
        )

    def test_code_named_auxiliary_is_judged_so(self) -> None:
        from emptyproof.analysis import RoleSummary

        found = RoleSummary(
            role="tooling",
            directories=("tools",),
            files=1,
            languages=("C++",),
            auxiliary=True,
            named="--auxiliary names it",
        )
        self.assertEqual(common.role_judgement(found), "judged as auxiliary code (--auxiliary names it)")
        tests = RoleSummary(
            role="test",
            directories=("tests",),
            files=1,
            languages=("C++",),
            auxiliary=True,
            named="tests are, automatically",
        )
        self.assertEqual(common.role_judgement(tests), "judged as auxiliary code (tests are, automatically)")

    def test_code_named_in_part_is_judged_the_product_but_for_those_parts(self) -> None:
        from emptyproof.analysis import RoleSummary

        several = RoleSummary(
            role="example",
            directories=("a", "b", "c"),
            files=3,
            languages=("C++",),
            named="--auxiliary names it",
            part=("a", "b"),
            unnamed=("c",),
        )
        self.assertTrue(common.role_judgement(several).startswith('judged as the product but for "a", "b" ('))


class SummaryTests(unittest.TestCase):
    """The line that sums the results up: how many checks, and how many of each outcome."""

    def _summary(self, *results: Result) -> str:
        return common.summary([Report(check=TESTS_RUN, result=result) for result in results])

    def test_the_checks_are_counted_by_outcome(self) -> None:
        found = self._summary(Result.passed(""), Result.skipped(""), Result.failed(""), Result.passed(""))
        self.assertEqual(found, "4 checks: 2 passed, 1 failed, 1 skipped")
        self.assertEqual(self._summary(Result.warned("", cause="core-only")), "1 check: 1 warned")

    def test_no_checks_is_said(self) -> None:
        self.assertEqual(self._summary(), "no checks were run")


class LanguageViewTests(unittest.TestCase):
    """One language's own view (upstream #388): where its files are, and what each check says of it."""

    def test_each_language_has_its_files_and_its_results(self) -> None:
        views = {view.language: view for view in language_views(_analysis())}
        python = views["Python"]
        self.assertEqual([place.directory for place in python.places], ["scripts"])
        checks = {result.check: result for result in python.results}
        self.assertIn("static-analysis", checks)
        self.assertNotIn("compile-commands", checks)  # a C and C++ check says nothing of Python
        self.assertIn("C++", views)

    def test_a_formats_results_come_through_its_ecosystem(self) -> None:
        """YAML's checks speak of it as Data."""
        workflow = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: cmake .\n"
        views = {
            view.language: view for view in language_views(_analysis({**MIXED, ".github/workflows/ci.yml": workflow}))
        }
        self.assertIn("data-wellformed", {result.check for result in views["YAML"].results})

    def test_a_language_without_files_or_checks_says_so(self) -> None:
        self.assertEqual(tui.language_page(_analysis(), "Rust"), "No Rust files were found.")
        lonely = LanguageView(language="Typst", files="1 file (10%)", places=(), results=())
        with mock.patch.object(tui, "language_views", return_value=[lonely]):
            self.assertIn("no check judges it", tui.language_page(_analysis(), "Typst"))

    def test_a_run_that_read_no_structure_has_no_views(self) -> None:
        unread = dataclasses.replace(_analysis(), structure=None)
        self.assertEqual((language_views(unread), common.unit_views(unread)), ([], []))

    def test_the_terminal_page_shows_the_view(self) -> None:
        page = tui.language_page(_analysis(), "Python")
        self.assertIn("Python", page)
        self.assertIn("scripts/", page)
        self.assertIn("static-analysis", page)


class UnitViewTests(unittest.TestCase):
    """The grid of units by languages, seen both ways: a language's verdict is its worst unit's, a unit's its worst
    language's (decided 2026-12-07)."""

    def test_worst_is_the_worst_status(self) -> None:
        self.assertEqual(common.worst([Status.PASS, Status.FAIL, Status.WARN]), Status.FAIL)
        self.assertEqual(common.worst([]), Status.SKIP)

    def test_each_unit_has_its_languages_results(self) -> None:
        views = common.unit_views(_analysis())
        self.assertEqual(views[0].unit, ".")
        root = {(result.check, result.place) for result in views[0].results}
        self.assertIn(("static-analysis", "Python"), root)
        self.assertIn(("static-analysis", "C++"), root)

    def test_the_terminal_pages_show_both_views(self) -> None:
        analysis = _analysis()
        unit = tui.unit_page(analysis, ".")
        self.assertIn("Each check, by language", unit)
        self.assertIn("static-analysis", unit)
        self.assertIn("Each check, by unit", tui.language_page(analysis, "Python"))
        self.assertEqual(tui.unit_page(analysis, "gone"), "There is no unit gone.")

    def test_checks_of_the_whole_project_are_a_view_of_their_own(self) -> None:
        analysis = _analysis()
        place = Placed(ecosystem="Rust", unit="", result=Result.failed("no"))
        whole = Report(check=TESTS_RUN, result=Result(status=Status.FAIL, message="no", places=(place,)))
        analysis = dataclasses.replace(analysis, reports=(*analysis.reports, whole))
        last = common.unit_views(analysis)[-1]
        self.assertEqual((last.unit, [(found.check, found.unit) for found in last.results]), ("", [("tests-run", "")]))
        self.assertIn("the whole project", tui.unit_page(analysis, ""))

    def test_a_unit_page_with_nothing_judged_or_to_do_or_too_wide_a_grid(self) -> None:
        analysis = _analysis()
        self.assertIn("no check judges it", tui.unit_page(dataclasses.replace(analysis, reports=()), "."))
        place = Placed(ecosystem="C++", unit=".", result=Result.passed("ok"))
        passing = Report(check=TESTS_RUN, result=Result(status=Status.PASS, message="ok", places=(place,)))
        judged = dataclasses.replace(analysis, reports=(passing,))
        self.assertNotIn("What needs work", tui.unit_page(judged, "."))
        with mock.patch.object(tui, "GRID_WIDTH", 10):
            self.assertIn(f"  tests-run  {tui.status_markup(Status.PASS)} C++", tui.unit_page(judged, "."))


class TerminalPageTextTests(unittest.TestCase):
    """The terminal pages word for word, from fixed views: the header, the grid and what needs work."""

    FAILED = LanguageResult(check="tests-run", status=Status.FAIL, message="no tests", place="Python", unit="the root")
    WHOLE = LanguageResult(check="coverage", status=Status.WARN, message="lines only", place="Python", unit="")
    ALL = LanguageResult(check="licensing", status=Status.FAIL, message="no licence", place="", unit="tools")

    def test_a_language_page(self) -> None:
        from emptyproof.project_map import Place

        view = LanguageView(
            language="Python",
            files="2 files (50%)",
            places=(Place(directory="scripts", role="tooling", files=1),),
            results=(self.FAILED, self.WHOLE),
        )
        with mock.patch.object(tui, "language_views", return_value=[view]):
            page = tui.language_page(_analysis(), "Python")
        self.assertEqual(
            page.split("\n"),
            [
                "[bold]Python[/] [bold red]✘[/]  [dim]2 files (50%)[/]",
                "",
                "  scripts/ [dim](1, tooling)[/]",
                "",
                "[bold]Each check, by unit[/] [dim](the language's verdict is the worst unit's)[/]",
                "             [bold]the root[/]  [bold]whole project[/]",
                "  coverage             [bold yellow]▲[/]            ",
                "  tests-run  [bold red]✘[/]                      ",
                "",
                "[bold]What needs work[/]",
                "[bold red]✘[/] tests-run [cyan]the root[/]: no tests",
                "[bold yellow]▲[/] coverage [cyan]the whole project[/]: lines only",
            ],
        )

    def test_a_unit_page(self) -> None:
        view = UnitView(unit="tools", role="tooling", systems="CMake", results=(self.FAILED, self.ALL))
        with mock.patch.object(tui, "unit_views", return_value=[view]):
            page = tui.unit_page(_analysis(), "tools")
        self.assertEqual(
            page.split("\n"),
            [
                "[bold]tools/[/] [bold red]✘[/]  [dim]tooling, built with CMake[/]",
                "",
                "[bold]Each check, by language[/] [dim](the unit's verdict is the worst language's)[/]",
                "             [bold]Python[/]  [bold]all[/]",
                "  licensing          [bold red]✘[/]  ",
                "  tests-run  [bold red]✘[/]          ",
                "",
                "[bold]What needs work[/]",
                "[bold red]✘[/] licensing [cyan]all languages[/]: no licence",
                "[bold red]✘[/] tests-run [cyan]Python[/]: no tests",
            ],
        )

    def test_pages_nothing_judges(self) -> None:
        """No verdict mark, and no grid; the whole project is built with nothing."""
        lonely = LanguageView(language="Typst", files="1 file (10%)", places=(), results=())
        with mock.patch.object(tui, "language_views", return_value=[lonely]):
            page = tui.language_page(_analysis(), "Typst")
        self.assertEqual(page, "[bold]Typst[/]   [dim]1 file (10%)[/]\n\n\n[dim]no check judges it[/]")
        units = [
            UnitView(unit="tools", role="tooling", systems="CMake", results=()),
            UnitView(unit="", role="", systems="", results=()),
        ]
        with mock.patch.object(tui, "unit_views", return_value=units):
            pages = [tui.unit_page(_analysis(), unit) for unit in ("tools", "")]
        self.assertEqual(
            pages,
            [
                "[bold]tools/[/]   [dim]tooling, built with CMake[/]\n\n[dim]no check judges it[/]",
                "[bold]the whole project[/] \n\n[dim]no check judges it[/]",
            ],
        )


class TextTests(unittest.TestCase):
    def test_the_report_says_what_was_detected_before_the_results(self) -> None:
        report = text.render(_analysis())
        detected, _, results = report.partition("\n\n")
        self.assertIn("  C++: build file CMakeLists.txt", detected)
        self.assertIn("  Unit the root (product): built with CMake;", detected)
        self.assertIn(
            "Code of tests: tests/ (1 file, C++): judged as auxiliary code (tests are, automatically)", detected
        )
        self.assertIn("Code of vendored code: third_party/ (1 file, C): other projects' code: never judged", detected)
        self.assertIn("  CI: none found", detected)
        self.assertRegex(detected, r"(?m)^  Read: [\d,]+ facts$")
        self.assertIn("[FAIL] ci-present:", results)
        self.assertRegex(report, r"\n\d+ checks: \d+ passed")

    def test_the_summary_is_followed_by_how_to_see_one_check_and_what_it_means(self) -> None:
        lines = text.render(_analysis()).splitlines()
        index = next(n for n, line in enumerate(lines) if re.match(r"\d+ checks: ", line))
        self.assertEqual(lines[index + 1], common.HOW_TO_READ_ON.replace("`", ""))
        self.assertIn("--only <check> -v", lines[index + 1])
        self.assertIn("--explain <check>", lines[index + 1])

    def test_the_score_lines_say_the_score_its_parts_its_losses_and_the_next_steps(self) -> None:
        self.assertEqual(
            text.score_lines(_one_slot_score()),
            [
                "Score: 50% · 1 of 2 gates in place",
                "By unit:",
                "  - app: 0% (0 of 1 slot)",
                "  - lib: 100% (1 of 1 slot)",
                "Where points are lost:",
                "  - Gates that fail: 50 points in 1 slot; put the gate in place in CI (each is a next step)",
                "      - gate (C++ in app): 50 points",
                "Next steps:",
                "  - gate (C++ in app): +50 points",
            ],
        )

    def test_a_cause_names_three_of_its_slots_and_counts_the_rest(self) -> None:
        def lost(gates: int) -> list[str]:
            lines = text.score_lines(scored([project_wide(f"gate-{n}", FAIL) for n in range(gates)]))
            return lines[lines.index("Where points are lost:") + 2 : lines.index("Next steps:")]

        self.assertEqual(lost(3), [f"      - gate-{n}: 33 points" for n in range(3)])
        self.assertEqual(lost(5), [*(f"      - gate-{n}: 20 points" for n in range(3)), "      - and 2 more"])

    def test_the_score_is_appended_when_asked(self) -> None:
        analysis = _analysis()
        self.assertNotIn("Score:", text.render(analysis))
        self.assertIn("Score: ", text.render(analysis, scored=True))
        self.assertIn("Next steps:", text.render(analysis, scored=True))

    def test_several_units_are_scored_each(self) -> None:
        lines = text.render(_units_analysis(), scored=True).splitlines()
        self.assertIn("By unit:", lines)
        self.assertIn("  - app: 0% (0 of 2 slots)", lines)
        self.assertIn("  - lib: 100% (2 of 2 slots)", lines)
        self.assertNotIn("By unit:", text.render(_analysis(), scored=True))

    def test_repeated_details_are_said_once(self) -> None:
        from emptyproof.core import Check
        from emptyproof.runner import Report

        report = Report(
            check=Check(name="c", description="", run=lambda _: Result.passed("")),
            result=Result.warned("m", "same", "same", "other", cause="core-only"),
        )
        self.assertEqual(text.report_lines([report]), ["[WARN] c: m", "    same", "    other"])

    def test_a_project_that_could_not_be_read_says_why(self) -> None:
        with temp_project(MIXED) as root:
            context = make_context(root)
            context._extracted = ExtractionError("the CI configuration", ValueError("broken"))
            analysis = analyse(context, discover().checks)
        self.assertRegex(text.render(analysis), r"could not be read: .*the CI configuration raised ValueError")


# The next steps of `each_kind_of_step`, in colour at 60 columns, each line's trailing spaces left out.
def _rule(title: str, width: int, colour: str = "36") -> str:
    """The rule that heads a section of the console report: its title in bold, then a line to the width."""
    return f"\x1b[1m{title}\x1b[0m \x1b[{colour}m{'─' * (width - len(title) - 1)}\x1b[0m"


def _header(*cells: str) -> str:
    """The header row of a table in the console report: each cell in bold, padded to its column."""
    return "\x1b[1m \x1b[0m \x1b[1m \x1b[0m".join(f"\x1b[1m{cell}\x1b[0m" for cell in cells)


def _named(name: str, rest: str) -> str:
    """A row of such a table that starts with a language's name, in the accent colour."""
    return f"\x1b[1;36m{name:<18}\x1b[0m   {rest}"


# What the console report says was detected in `_detected_analysis`, 100 columns wide, before the code by role.
DETECTED_IN_COLOUR = (
    _rule("What was detected", 100),
    _header("Language or format", "Recognised by                        "),
    "─" * 58,
    _named("C++", "build file CMakeLists.txt, .cpp files"),
    _named("JavaScript", ".js files"),
    _named("Data", ".json files, .yml files"),
    _named("Python", ".py files"),
    _named("CMake", "CMakeLists.txt files"),
    _header("Language or format", "Files        ", "Where                     "),
    "─" * 63,
    _named("C++", "2 files (29%)   src/ (1), tests/ (1, test)"),
    _named("CMake", "1 file (14%)    the root (1)"),
    _named("JSON", "1 file (14%)    web/ (1)"),
    _named("JavaScript", "1 file (14%)    web/ (1)"),
    _named("Python", "1 file (14%)    scripts/ (1, tooling)"),
    _named("YAML", "1 file (14%)    .github/workflows/ (1, ci)"),
    _header("Language or format", "What the tools reach        "),
    "─" * 49,
    _named("C++", "src/ (0 lines): clang-format"),
    _header("Unit        ", "Role   ", "Built with", "Languages and formats   "),
    "─" * 62,
    ". (the root)   product   CMake        C++, CMake, Python, YAML",
    "web            product   npm          JSON, JavaScript",
)

# The TUI's page of the same, before what is shown of the project but not judged.
DETECTED_PAGE = """\
[bold]Languages and formats[/]
  [cyan]C++[/]: build file CMakeLists.txt, .cpp files
  [cyan]JavaScript[/]: .js files
  [cyan]Data[/]: .json files, .yml files
  [cyan]Python[/]: .py files
  [cyan]CMake[/]: CMakeLists.txt files

[bold]Where the files are[/]
  [cyan]C++[/]: 2 files (29%) in src/ (1), tests/ (1, test)
  [cyan]CMake[/]: 1 file (14%) in the root (1)
  [cyan]JSON[/]: 1 file (14%) in web/ (1)
  [cyan]JavaScript[/]: 1 file (14%) in web/ (1)
  [cyan]Python[/]: 1 file (14%) in scripts/ (1, tooling)
  [cyan]YAML[/]: 1 file (14%) in .github/workflows/ (1, ci)

[bold]What the tools reach[/]
  [cyan]C++[/]: src/ (0 lines): clang-format

[bold]Units[/]
  [cyan].[/] (product): built with CMake; C++, CMake, Python, YAML
  [cyan]web[/] (product): built with npm; JSON, JavaScript

[bold]Code by role[/]
  the product: src/, web/ (2 files, C++, JavaScript)
    [dim]judged as the product[/]
  tests: tests/ (1 file, C++)
    [dim]judged as auxiliary code (tests are, automatically)[/]
  tooling: scripts/ (1 file, Python)
    [dim]judged as the product; naming "scripts" under \\[auxiliary] in .emptyproof.toml would judge it as \
auxiliary[/]
  vendored code: third_party/ (1 file, C)
    [dim]other projects' code: never judged[/]

[bold]CI[/]: GitHub Actions: 3 jobs in 1 file
  .github/workflows/ci.yml: build [dim]linux / Python 3.13, clang[/]
  .github/workflows/ci.yml: docs [dim]unknown / -[/]
  made up [dim]- / -[/]"""
HOW_IT_WAS_READ = """\


[bold]How it was read[/]
  one: 1 fact, 0.50 s
  Working out what each CI job builds, and on what: 1,500 facts, 0.50 s"""

# A bar of the console report in colour: rich draws it, by the terminal's colours and characters.
BAR = re.compile(r"(?:\x1b\[[0-9;]*m[━╸╺ -]+\x1b\[0m)+")

STEPS_IN_COLOUR = (
    "",
    "\x1b[1mNext steps\x1b[0m",
    "\x1b[1;32m+33.3\x1b[0m  \x1b[1mnot read\x1b[0m\x1b[36m  ci.yml:7\x1b[0m",
    "       \x1b[2mthe action o/a@v1: its action.yml is not read; pass \x1b[0m",
    "       \x1b[2m--fetch to read it\x1b[0m",
    "\x1b[1;32m+33.3\x1b[0m  \x1b[1mcoverage\x1b[0m\x1b[36m  C++ in lib\x1b[0m",
    "       \x1b[2mrun gcovr\x1b[0m",
    "\x1b[1;32m+25.0\x1b[0m  \x1b[1mfuzz-testing\x1b[0m\x1b[36m  C++\x1b[0m",
    "",
    "\x1b[1;32m +8.3\x1b[0m  \x1b[1mlicense\x1b[0m",
    "       \x1b[2mlicense FAIL\x1b[0m",
    "",
)

# The top next steps of `each_kind_of_step` in the HTML report, the unread item's gate as `unread`.
TOP_STEPS = (
    '<ol style="padding-left:1.2rem;margin:0">'
    '<li><strong style="color:var(--pass)">+33.3</strong> {unread} <span class=muted>(ci.yml:7)</span><br>'
    "<span class=muted>the action o/a@v1: its action.yml is not read; pass --fetch to read it</span></li>"
    '<li><strong style="color:var(--pass)">+33.3</strong> <a href="#check-coverage--cpp--lib"><code>coverage</code></a>'
    " <span class=muted>(C++ in lib)</span><br><span class=muted>run gcovr</span></li>"
    '<li><strong style="color:var(--pass)">+25.0</strong> '
    '<a href="#check-fuzz-testing--cpp--root"><code>fuzz-testing</code></a> <span class=muted>(C++)</span></li>'
    '<li><strong style="color:var(--pass)">+8.3</strong> <a href="#check-license--project"><code>license</code></a>'
    "<br><span class=muted>license FAIL</span></li></ol>"
)
UNREAD_URL = f"https://github.com/o/r/blob/{'c' * 40}/ci.yml#L7"

# The next steps table of `each_kind_of_step`.
STEPS_TABLE = (
    '<div class="table-wrap"><table><caption class="sr-only">Next steps</caption><thead><tr>'
    '<th scope="col">Points</th><th scope="col">Gate</th><th scope="col">Where</th><th scope="col">Now</th>'
    '<th scope="col">What was found</th></tr></thead><tbody>'
    '<tr id="step-unread-b888867e44b2"><td><strong class="plus">+33.3</strong></td><td>not read</td><td>ci.yml:7</td>'
    '<td><span class="pill s-UNKNOWN">? UNKNOWN</span></td><td>the action o/a@v1: its action.yml is not read<br>'
    '<span class="muted">pass --fetch to read it</span></td></tr>'
    '<tr id="step-coverage--cpp--lib"><td><strong class="plus">+33.3</strong></td>'
    '<td><a href="#check-coverage--cpp--lib"><code>coverage</code></a></td><td>C++ in lib</td>'
    '<td><span class="pill s-FAIL">✘ FAIL</span></td><td>no coverage<br><span class="muted">run gcovr</span></td></tr>'
    '<tr id="step-fuzz-testing--cpp--root"><td><strong class="plus">+25.0</strong></td>'
    '<td><a href="#check-fuzz-testing--cpp--root"><code>fuzz-testing</code></a></td><td>C++</td>'
    '<td><span class="pill s-FAIL">✘ FAIL</span></td><td></td></tr>'
    '<tr id="step-license--project"><td><strong class="plus">+8.3</strong></td>'
    '<td><a href="#check-license--project"><code>license</code></a></td><td>the whole project</td>'
    '<td><span class="pill s-FAIL">✘ FAIL</span></td><td>license FAIL</td></tr></tbody></table></div>'
)


@requires_rich
class ConsoleTests(unittest.TestCase):
    bare: ClassVar[Analysis]  # the analysis of MIXED with no results, for a score of its own

    @classmethod
    def setUpClass(cls) -> None:
        cls.bare = dataclasses.replace(_analysis(), reports=())

    def _render(self, analysis: Analysis, **options: bool) -> str:
        stream = io.StringIO()
        console_view.render(analysis, stream, width=120, **options)
        return re.sub(r"\x1b\[[0-9;]*m", "", stream.getvalue())

    def test_the_report_has_a_header_detection_results_and_score(self) -> None:
        output = self._render(_analysis())
        for expected in ("emptyproof", "What was detected", "Recognised by", "Code: tests", "Build", "Score"):
            with self.subTest(expected=expected):
                self.assertIn(expected, output)
        self.assertRegex(output, r"\d+% +\S+ +\d+ of \d+ gates in place")
        self.assertNotIn("Level", output)

    def test_the_header_names_the_validator_the_project_and_its_commit_in_colour(self) -> None:
        git = Git(commit="0123456789abcdef", branch="main", web="https://github.com/o/r")
        analysis = dataclasses.replace(self.bare, validator="1.2.3", git=git, score=None)
        stream = io.StringIO()
        # A legacy Windows console draws square corners; the header is pinned as a VT terminal draws it.
        with (
            mock.patch.dict("os.environ", {"TERM": "xterm", "NO_COLOR": ""}),
            mock.patch("rich.console.detect_legacy_windows", return_value=False),
        ):
            console_view.render(analysis, stream, width=80)
        output = stream.getvalue()
        cyan, off = "\x1b[36m", "\x1b[0m"
        self.assertEqual(
            output[: output.index("╯") + 1],
            f"{cyan}╭─{off}{cyan} {off}\x1b[1;36memptyproof {off}\x1b[2;36m1.2.3{off}{cyan} {off}{cyan}{'─' * 58}{off}"
            f"{cyan}─╮{off}\n"
            f"{cyan}│{off} \x1b[1;36mo/r{off}\x1b[2m  main @ 0123456789{off}{' ' * 55}{cyan}│{off}\n"
            f"{cyan}│{off} \x1b[2mno checks were run{off}{' ' * 59}{cyan}│{off}\n"
            f"{cyan}│{off} \x1b[2m{plain(common.HOW_TO_READ_ON)}{off}  {cyan}│{off}\n"
            f"{cyan}╰{'─' * 78}╯",
        )

    def _steps(self, found: Score, *, verbose: bool = False, width: int = 60) -> str:
        """The console report's next steps of `found`, in colour."""
        stream = io.StringIO()
        analysis = dataclasses.replace(self.bare, score=found)
        with mock.patch.dict("os.environ", {"TERM": "xterm", "NO_COLOR": ""}):
            console_view.render(analysis, stream, verbose=verbose, width=width)
        output = stream.getvalue()
        notes = output.find(f"\n\x1b[1m{NOTES_TITLE}")
        return output[output.index("\n\x1b[1mNext steps") : notes if notes >= 0 else None]

    def test_each_next_step_says_its_points_gate_where_and_what_to_do(self) -> None:
        lines = tuple(line.rstrip() for line in self._steps(each_kind_of_step()).split("\n"))
        self.assertEqual(lines, STEPS_IN_COLOUR)

    def test_the_points_are_never_wrapped(self) -> None:
        output = re.sub(r"\x1b\[[0-9;]*m", "", self._steps(each_kind_of_step(), width=12))
        self.assertEqual(re.findall(r"\+[0-9.]+", output), ["+33.3", "+33.3", "+25.0", "+8.3"])

    def test_past_eight_next_steps_the_rest_are_counted_unless_verbose(self) -> None:
        nine = scored([project_wide(f"gate-{n}", FAIL) for n in range(9)])
        output = self._steps(nine)
        self.assertEqual(output.count("+11.1"), 8)
        self.assertTrue(output.endswith("\n\x1b[2;3m… 1 more (--verbose)\x1b[0m\n"))
        verbose = self._steps(nine, verbose=True)
        self.assertEqual((verbose.count("+11.1"), verbose.count("more")), (9, 0))
        self.assertNotIn("more", self._steps(scored([project_wide(f"gate-{n}", FAIL) for n in range(8)])))

    def test_code_named_apart_is_listed_with_the_score(self) -> None:
        score_lines = self._section(self._lines(_named_analysis(), width=100), "Score")
        self.assertEqual(
            score_lines[score_lines.index("") :],
            [
                "",
                "\x1b[1mCode named apart\x1b[0m"
                "\x1b[2m  what decided which code was judged; it costs no points itself\x1b[0m",
                "  auxiliary: tools (a generator)",
                "",
            ],
        )

    def test_the_header_says_how_to_see_one_check_and_what_it_means(self) -> None:
        output = self._render(_analysis())
        self.assertIn(common.HOW_TO_READ_ON.replace("`", ""), output)

    def test_a_place_s_details_use_the_full_width(self) -> None:
        detail = "word " * 30
        report = Report(
            check=Check(name="static-analysis", description="x", run=lambda _: Result.passed("")),
            result=Result(
                status=Status.FAIL,
                message="C++: none; Python: none",
                places=(
                    Placed(ecosystem="C++", unit=".", result=Result.failed("none", detail.strip())),
                    Placed(ecosystem="Python", unit=".", result=Result.failed("none")),
                ),
            ),
        )
        output = self._render(dataclasses.replace(_analysis(), reports=(report,), score=None))
        self.assertRegex(output, r"✘ FAIL static-analysis *\n +✘ FAIL C\+\+ *\n +none *\n")
        line = next(line for line in output.splitlines() if line.strip().startswith("word"))
        self.assertGreater(len(line.strip()), 100)

    def test_several_units_are_scored_each(self) -> None:
        output = self._render(_units_analysis())
        self.assertRegex(output, r"By unit\n.*\napp +\S+ +0% +0 of 2 slots")
        self.assertRegex(output, r"lib +\S+ +100% +2 of 2 slots")
        self.assertNotIn("By unit", self._render(_analysis()))

    def _lines(self, analysis: Analysis, *, colour: bool = True, verbose: bool = False, width: int = 80) -> list[str]:
        """The console report's lines as a terminal of sixteen colours shows them, or one of none."""
        stream = io.StringIO()
        with mock.patch.dict("os.environ", {"TERM": "xterm", "COLORTERM": "", "NO_COLOR": "" if colour else "1"}):
            console_view.render(analysis, stream, verbose=verbose, width=width)
        return [line.rstrip() for line in stream.getvalue().split("\n")]

    def _section(self, lines: list[str], title: str) -> list[str]:
        """The lines from the rule titled `title` to the report's end, or to its notes, which end it (#686)."""
        start = next(index for index, line in enumerate(lines) if line.startswith(f"\x1b[1m{title}\x1b[0m"))
        notes = [index for index, line in enumerate(lines) if line.startswith(f"\x1b[1m{NOTES_TITLE}\x1b[0m")]
        return lines[start : notes[0] if notes and notes[0] > start else None]

    def test_what_was_detected_is_shown_in_tables(self) -> None:
        detected = self._section(self._lines(_detected_analysis(), width=100), "What was detected")
        self.assertEqual(tuple(detected[: len(DETECTED_IN_COLOUR)]), DETECTED_IN_COLOUR)

    def test_verbose_says_what_each_stage_found(self) -> None:
        dim = ["\x1b[2m    one: 1 fact\x1b[0m", "\x1b[2m    the CI jobs: 1,500 facts\x1b[0m"]
        verbose = self._section(self._lines(_detected_analysis(), verbose=True), "What was detected")
        read = next(index for index, line in enumerate(verbose) if line.startswith("\x1b[1mRead"))
        self.assertEqual(verbose[read + 1 : read + 4], [*dim, ""])
        self.assertNotIn(dim[0], self._lines(_detected_analysis()))

    def _skipping(self, *checks: str) -> Analysis:
        """An analysis whose only results are that `checks` do not apply."""
        reports = tuple(
            Report(check=dataclasses.replace(TESTS_RUN, name=name), result=Result.skipped(f"no {name}"))
            for name in checks
        )
        return dataclasses.replace(self.bare, reports=reports, score=None)

    def test_the_report_ends_with_the_notes_why_each_skipped_check_does_not_apply(self) -> None:
        """Every note, verbose or not (#686)."""
        for verbose in (False, True):
            with self.subTest(verbose=verbose):
                lines = self._lines(self._skipping("fuzz-testing", "type-checking"), verbose=verbose)
                notes = self._section(lines, NOTES_TITLE)
                self.assertEqual(
                    [lines[lines.index(notes[0]) - 1], *notes[:3]],
                    [
                        "",
                        _rule(NOTES_TITLE, 80, "90"),
                        "  \x1b[1mfuzz-testing: \x1b[0m\x1b[2mno fuzz-testing\x1b[0m",
                        "  \x1b[1mtype-checking: \x1b[0m\x1b[2mno type-checking\x1b[0m",
                    ],
                )
                self.assertEqual(notes[-2:], ["", ""])
        self.assertEqual([line for line in self._lines(self.bare, verbose=True) if "Not applicable" in line], [])

    def _score(self, found: Score, *, colour: bool = True) -> list[str]:
        """The score's own lines: the rule, the score and each part's bar, the bars of a report in colour cut."""
        section = self._section(self._lines(dataclasses.replace(self.bare, score=found), colour=colour), "Score")
        return [BAR.sub("<bar>", line) for line in section[: section.index("")]]

    def test_the_score_is_shown_with_a_bar_for_it_and_for_each_part(self) -> None:
        self.assertEqual(
            self._score(_one_slot_score(), colour=False),
            [
                f"\x1b[1mScore\x1b[0m {'─' * 74}",
                "\x1b[1m50%\x1b[0m  ███████████████░░░░░░░░░░░░░░░  \x1b[2m1 of 2 gates in place\x1b[0m",
                "\x1b[2m50% · 1 of 2 gates in place\x1b[0m",
                "\x1b[1mBy language\x1b[0m",
                "C++    ██████████░░░░░░░░░░    50%    \x1b[2m1 of 2 slots\x1b[0m",
                "\x1b[1mBy unit\x1b[0m",
                "app    ░░░░░░░░░░░░░░░░░░░░    0%      \x1b[2m0 of 1 slot\x1b[0m",
                "lib    ████████████████████    \x1b[1m100%\x1b[0m    \x1b[2m1 of 1 slot\x1b[0m",
            ],
        )

    def test_the_score_and_its_parts_are_coloured_by_how_much_is_in_place(self) -> None:
        self.assertEqual(
            self._score(_one_slot_score()),
            [
                _rule("Score", 80),
                "\x1b[1;33m50%\x1b[0m  <bar>  \x1b[2m1 of 2 gates in place\x1b[0m",
                "\x1b[2m50% · 1 of 2 gates in place\x1b[0m",
                "\x1b[1mBy language\x1b[0m",
                "\x1b[36mC++\x1b[0m    <bar>    \x1b[33m50%\x1b[0m    \x1b[2m1 of 2 slots\x1b[0m",
                "\x1b[1mBy unit\x1b[0m",
                "\x1b[36mapp\x1b[0m    <bar>    \x1b[31m0%  \x1b[0m    \x1b[2m0 of 1 slot\x1b[0m",
                "\x1b[36mlib\x1b[0m    <bar>    \x1b[1;32m100%\x1b[0m    \x1b[2m1 of 1 slot\x1b[0m",
            ],
        )

    def test_a_score_of_one_part_has_no_heading_and_says_its_extra_credit(self) -> None:
        extra = scored(gate("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck")))
        self.assertEqual(
            self._score(extra, colour=False)[1:],
            [
                "\x1b[1m125%\x1b[0m  ██████████████████████████████  \x1b[2m1 gate in place, +25 extra credit\x1b[0m",
                "\x1b[2m125% · 1 gate in place, +25 extra credit\x1b[0m",
                "C++    ████████████████████    \x1b[1m100%\x1b[0m    \x1b[2m2 of 2 slots\x1b[0m",
            ],
        )

    def test_a_result_of_several_places_has_a_line_for_each(self) -> None:
        output = self._render(_analysis())
        self.assertRegex(output, r"✘ FAIL C\+\+ *\n +no static analyzer runs")
        self.assertRegex(output, r"✘ FAIL Python *\n +no static analyzer runs")  # scripts/ is product code

    def test_long_details_are_cut_unless_verbose(self) -> None:
        analysis = _analysis(fixture="well_configured_cpp")
        self.assertIn("more (--verbose shows them)", self._render(analysis))
        self.assertNotIn("more (--verbose shows them)", self._render(analysis, verbose=True))

    def test_a_project_that_could_not_be_read_says_why(self) -> None:
        with temp_project(MIXED) as root:
            context = make_context(root)
            context._extracted = ExtractionError("the CI configuration", ValueError("broken"))
            lines = self._lines(analyse(context, discover().checks), width=120)
        why = "the facts could not be extracted: the CI configuration raised ValueError: broken"
        self.assertEqual(
            self._section(lines, "What was detected")[:2],
            [_rule("What was detected", 120), f"\x1b[1;31mThe project could not be read: {why}\x1b[0m"],
        )

    def test_the_score_is_coloured_by_how_much_is_in_place(self) -> None:
        styles = [console_view.score_style(percent) for percent in (100, 80, 60, 10)]
        self.assertEqual(styles, ["bold green", "green", "yellow", "red"])

    def test_a_checkout_shows_its_branch_and_commit_and_unknown_suffixes_are_listed(self) -> None:
        from emptyproof.analysis import Git

        analysis = _analysis({**MIXED, "data/a.zyx": "", "data/b.zyx": ""})
        output = self._render(dataclasses.replace(analysis, git=Git(commit="c" * 40, branch="main")))
        self.assertIn(f"main @ {'c' * 10}", output)
        self.assertRegex(output, r"Not recognised +\.zyx \(2\)")

    def test_without_rich_installed_nothing_is_imported(self) -> None:
        with mock.patch("importlib.import_module", side_effect=ImportError("rich")):
            self.assertIsNone(console_view._import_rich())

    def test_without_rich_it_is_an_error(self) -> None:
        with mock.patch.object(console_view, "_rich", None):
            self.assertFalse(console_view.available())
            with self.assertRaisesRegex(console_view.ConsoleError, "rich is not available"):
                console_view.render(_analysis(), io.StringIO())


class HtmlRunTests(unittest.TestCase):
    def test_the_run_section_shows_each_stage_s_share_the_version_and_the_options(self) -> None:
        stages = (Stage(name="a", seconds=0.1, found=1), Stage(name="b", seconds=0.2, found=3))
        options = {"exclude": [], "max_file_size": 5, "local_checks": None}
        analysis = dataclasses.replace(_analysis(), validator="1.2.3", stages=stages, options=options)
        self.assertIn(
            '<section class="wrap" id="run"><h2>How it was read</h2><div class="grid two">'
            '<div class="card"><h3>Extraction stages</h3><div class="stages">'
            f'<div class="stage"><div>a</div>{html.bar(25.0)}<div class="n">1</div></div>'
            f'<div class="stage"><div>b</div>{html.bar(75.0)}<div class="n">3</div></div></div>'
            f'<p class="muted" style="margin-bottom:0">{html.e(common.reading(analysis))}; facts found by each stage.'
            '</p></div><div class="card"><h3>Run</h3><table><caption class="sr-only">Run</caption><tbody>'
            "<tr><td>Validator</td><td>emptyproof 1.2.3</td></tr>"
            f"<tr><td>Checks</td><td>{html.e(common.summary(analysis.reports))}</td></tr>"
            "<tr><td><code>exclude</code></td><td>-</td></tr><tr><td><code>max_file_size</code></td><td>5</td></tr>"
            "<tr><td><code>local_checks</code></td><td>-</td></tr></tbody></table></div></div></section>",
            html.render(analysis),
        )

    def test_stages_that_found_nothing_show_empty_bars(self) -> None:
        analysis = dataclasses.replace(_analysis(), stages=(Stage(name="a", seconds=0.1, found=0),))
        self.assertIn(
            f'<div class="stage"><div>a</div>{html.bar(0.0)}<div class="n">0</div></div>', html.render(analysis)
        )


class HtmlTests(unittest.TestCase):
    analysis: ClassVar[Analysis]
    document: ClassVar[str]
    tags: ClassVar[_Tags]

    @classmethod
    def setUpClass(cls) -> None:
        cls.analysis = _analysis()
        cls.document = html.render(cls.analysis)
        cls.tags = _Tags()
        cls.tags.feed(cls.document)

    def _document(self, found: Score | None, git: Git | None = None) -> str:
        return html.render(dataclasses.replace(self.analysis, score=found, git=git or Git()))

    def _top_steps(self, found: Score, git: Git | None = None) -> str:
        document = self._document(found, git)
        start = document.index("<h3>Next steps</h3>") + len("<h3>Next steps</h3>")
        return document[start : document.index('<p style="margin-bottom:0"><a href="#next">')]

    def test_the_top_five_next_steps_link_their_places_and_say_what_to_do(self) -> None:
        found = each_kind_of_step()
        self.assertEqual(self._top_steps(found, GIT), TOP_STEPS.format(unread=f'<a href="{UNREAD_URL}">not read</a>'))
        self.assertEqual(self._top_steps(found), TOP_STEPS.format(unread="not read"))
        six = scored([project_wide(f"gate-{n}", FAIL) for n in range(6)])
        self.assertEqual(self._top_steps(six).count("<li>"), 5)
        self.assertEqual(self._top_steps(scored()), "<p>Every gate is in place.</p>")

    def test_the_next_steps_table_says_each_step_s_gate_where_and_what_was_found(self) -> None:
        document = self._document(each_kind_of_step())
        start = document.index('<div class="table-wrap"><table><caption class="sr-only">Next steps</caption>')
        end = document.index("</table></div>", start) + len("</table></div>")
        self.assertEqual(document[start:end], STEPS_TABLE)

    def test_the_overview_has_the_breakdowns_and_the_top_next_steps(self) -> None:
        document = self._document(_units_score(lib=Status.PASS, app=Status.FAIL))
        found = document[document.index('<div class="wrap grid two">') :]
        self.assertTrue(found.startswith('<div class="wrap grid two"><div class="card"><h3>Gates in place, by '))
        self.assertIn('</div><h3>Gates in place, by unit</h3><div class="breakdown">', found)
        self.assertIn('<a href="#next">All next steps →</a></p></div></div><section class="wrap" id="detected">', found)
        unscored = self._document(None)
        self.assertIn('</div></div></section><section class="wrap" id="detected">', unscored)

    def test_every_section_the_navigation_links_is_in_the_report(self) -> None:
        """compiler-explorer's report, whose facts could not be extracted, linked to sections it did not have."""
        error = ExtractionError("local automation", IndexError("tuple index out of range"))
        for analysis in (
            self.analysis,
            dataclasses.replace(self.analysis, structure=None, error=error, score=None, reports=()),
        ):
            document = html.render(analysis)
            for anchor in re.findall(r'href="#([\w-]+)"', document):
                self.assertIn(f'id="{anchor}"', document)

    def test_the_hero_shows_the_counts_once_and_the_run_says_them_in_words(self) -> None:
        page = self.document
        hero = page[page.index('id="overview"') : page.index("</section>", page.index('id="overview"'))]
        run = page[page.index('id="run"') :]
        sentence = common.summary(self.analysis.reports)
        self.assertNotIn(sentence, hero)
        self.assertIn(sentence, run)

    def test_it_is_one_self_contained_document(self) -> None:
        self.assertTrue(self.document.startswith("<!DOCTYPE html>"))
        self.assertEqual(self.tags.external, [])
        self.assertIn("<style>", self.document)
        self.assertEqual(self.tags.unbalanced, [])

    def test_it_has_every_section(self) -> None:
        for anchor, _ in html.SECTIONS:
            with self.subTest(section=anchor):
                self.assertIn(anchor, self.tags.ids)

    def test_every_check_has_a_result_to_link_to(self) -> None:
        for report in self.analysis.reports:
            self.assertIn(check_id(report.check.name), self.tags.ids)

    def test_each_language_links_to_its_own_view(self) -> None:
        self.assertIn("language-python", self.tags.ids)
        self.assertIn('href="#language-python"', self.document)
        self.assertIn(".language-view:target", self.document)  # shown when its link is followed

    def test_arrow_keys_open_and_close_the_trees(self) -> None:
        self.assertIn("ArrowRight", self.document)
        self.assertIn("ArrowLeft", self.document)

    def test_what_the_project_supplies_is_escaped(self) -> None:
        # A job's name, not a file's: Windows forbids "<" in a file name.
        workflow = "on: push\njobs:\n  evil:\n    name: evil<script>alert(1)</script>\n    runs-on: ubuntu-latest\n"
        workflow += "    steps:\n      - run: pytest\n"
        with temp_project({**MIXED, ".github/workflows/ci.yml": workflow}) as root:
            document = html.render(analyse(make_context(root), discover().checks))
        self.assertNotIn("<script>alert", document)
        self.assertIn("evil&lt;script&gt;alert(1)", document)  # in the page
        self.assertIn("evil\\u003cscript>alert(1)\\u003c/script>", document)  # in the facts' JSON, no "<" to end it

    def test_the_facts_travel_as_json_with_each_kind_described(self) -> None:
        payload = self.document.split('<script type="application/json" id="facts-data">', 1)[1]
        data = json.loads(payload.split("</script>", 1)[0])
        self.assertEqual(len(data["facts"]), len(self.analysis.facts.all))
        kinds = {kind: doc for kind, _, doc in data["kinds"]}
        self.assertIn("SourceFile", kinds)
        self.assertTrue(kinds["SourceFile"].startswith("A source file"))

    def test_the_score_and_the_roles_are_explained(self) -> None:
        self.assertIn("100% means every quality gate", self.document)
        self.assertIn("under [auxiliary] in .emptyproof.toml would judge it as auxiliary", self.document)
        self.assertIn("examples included", self.document)

    def test_a_unit_s_auxiliary_code_has_its_own_ids_and_matrix_column(self) -> None:
        """#934: Kotlin named auxiliary beside Java, both JVM in the root: two places, each with its id and cell."""
        files = {"build.gradle": "plugins { id 'java' }\n", "src/main/java/A.java": "class A {}\n", "tools/B.kt": ""}
        with temp_project(files) as root:
            analysis = analyse(make_context(root, auxiliary=("kotlin",)), checks_named("static-analysis"))
        document = html.render(analysis)
        ids = re.findall(r' id="([^"]+)"', document)
        self.assertEqual(sorted({found for found in ids if ids.count(found) > 1}), [])
        self.assertIn("check-static-analysis--jvm--root--auxiliary", ids)
        self.assertIn("check-static-analysis--jvm--root", ids)
        matrix = document.split('id="matrix"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(matrix.count('<td class="cell'), 2)
        self.assertIn("<span>JVM (auxiliary)</span>", matrix)

    def test_the_matrix_heads_and_links_each_ecosystem_unit_and_auxiliary_code(self) -> None:
        """#934: a unit's auxiliary code beside its product code is a column of its own."""
        places = (_at("Python", "."), _at("C++", ".", "scripts"), _at("C++", "."))
        found = _matrix(self.analysis, *places, _at("Python", "tests", "tests"), _at("Python", ""))
        self.assertIn('<thead><tr><th scope="col">Check</th><th scope="col" class="col">', found)
        self.assertIn('C++</span></th><th scope="col" class="col"><span>C++ (auxiliary)', found)
        self.assertEqual(_heads(found), ["C++", "C++ (auxiliary)", "Python", "Python", "Python · tests"])
        where = ("cpp--root", "cpp--root--auxiliary", "python--root", "python", "python--tests--auxiliary")
        self.assertEqual(re.findall(r'<a href="#check-lint--([^"]+)"', found), list(where))
        # A unit is named only beside another.
        self.assertEqual(_heads(_matrix(self.analysis, _at("C++", "lib"))), ["C++"])
        self.assertEqual(_heads(_matrix(self.analysis, _at("C++", "."), _at("C++", "lib"))), ["C++", "C++ · lib"])

    def test_each_check_lists_its_places_with_their_status_result_and_tools(self) -> None:
        tools = Placed(ecosystem="C++", unit=".", result=Result.failed("a & b"), tools=("clang-tidy", "cppcheck"))
        aux = Placed(ecosystem="C++", unit=".", result=Result.passed("fine"), auxiliary=("scripts",))
        lint = Report(
            check=dataclasses.replace(TESTS_RUN, name="lint"),
            result=Result(status=Status.FAIL, message="x", places=(tools, aux)),
        )
        tidy = Report(
            check=dataclasses.replace(TESTS_RUN, name="tidy"),
            result=Result(status=Status.FAIL, message="x", places=(tools,)),
        )
        licence = Report(check=dataclasses.replace(TESTS_RUN, name="license"), result=Result.passed("MIT"))
        document = html.render(dataclasses.replace(self.analysis, reports=(lint, tidy, licence), score=None))
        self.assertIn(PLACES_LINT, document)
        self.assertIn(
            '<caption class="sr-only">license, by place</caption><thead><tr><th scope="col">Where</th><th sc'
            'ope="col">Status</th><th scope="col">Result</th><th scope="col">Tools</th></tr></thead><tbody><'
            'tr id="check-license--project"><td>the whole project</td><td><span class="pill s-PASS">✔ PASS</'
            'span></td><td>MIT</td><td><span class="muted">-</span></td></tr></tbody></table></div>',
            document,
        )
        start = document.index('<section class="wrap" id="matrix">')
        self.assertEqual(document[start : document.index("</section>", start) + len("</section>")], MATRIX)
        # With no place to show, there is no matrix.
        alone = html.render(dataclasses.replace(self.analysis, reports=(licence,), score=None))
        facts = alone.index('<section class="wrap" id="facts"')
        self.assertTrue(alone[:facts].endswith("</div></details></div></section>"), alone[facts - 40 : facts])

    def test_slots_of_older_nights_name_auxiliary_places_by_their_tier(self) -> None:
        older = {"check": "lint", "ecosystem": "C++", "unit": "."}
        self.assertEqual(html.slot_place(older), "check-lint--cpp--root")
        self.assertEqual(html.slot_place({**older, "tier": "auxiliary"}), "check-lint--cpp--root--auxiliary")
        self.assertEqual(html.slot_place({**older, "place": "check-x"}), "check-x")
        steps = [
            {**older, "points": 1, "status": "FAIL"},
            {**older, "points": 1, "status": "FAIL", "tier": "auxiliary"},
        ]
        table = html.steps_table(steps, gate=lambda _step: "lint")
        self.assertEqual(
            re.findall(r' id="(step-[^"]+)"', table), ["step-lint--cpp--root", "step-lint--cpp--root--auxiliary"]
        )

    def test_a_next_step_of_auxiliary_code_links_its_place(self) -> None:
        analysis = dataclasses.replace(TESTS_RUN, name="static-analysis")
        aux = Result(status=Status.FAIL, message="", places=(place(FAIL, auxiliary=("tests",)),))
        document = self._top_steps(score([Report(check=analysis, result=aux)]))
        link = '<a href="#check-static-analysis--cpp--root--auxiliary"><code>static-analysis</code></a>'
        self.assertIn(link, document)

    def test_several_units_are_scored_each(self) -> None:
        document = html.render(_units_analysis())
        self.assertIn("<h3>Gates in place, by unit</h3>", document)
        self.assertIn("<div>lib</div>", document)
        self.assertNotIn("by unit", self.document)

    def test_each_language_links_to_its_page(self) -> None:
        url = "https://found-empty.github.io/emptyproof/docs/ecosystems/cpp.html"
        self.assertIn(f'<a href="{url}"><strong>C++</strong></a>', self.document)

    def test_a_checkout_links_its_files_and_commit(self) -> None:
        from emptyproof.analysis import Git

        git = Git(commit="a" * 40, branch="main", web="https://github.com/o/r")
        analysis = dataclasses.replace(self.analysis, git=git)
        document = html.render(analysis)
        self.assertIn(f"https://github.com/o/r/commit/{'a' * 40}", document)
        self.assertIn(f"https://github.com/o/r/blob/{'a' * 40}/src/main.cpp", document)

    def _ci_jobs(self, jobs: int) -> str:
        """What the CI card of a project with so many jobs holds after its heading, each table's rows counted."""
        job = {"runs-on": "ubuntu-latest", "steps": [{"run": "make"}]}
        workflow = {".github/workflows/ci.yml": json.dumps({"jobs": {f"job{n}": job for n in range(jobs)}})}
        document = html.render(_analysis({**MIXED, **(workflow if jobs else {})}))
        card = document.split('<h3>CI <span class="muted" style="font-weight:400">', 1)[1].split("</span></h3>", 1)[1]
        held = card.split('</div><div class="card" style="margin-top:1rem" id="about">', 1)[0]
        return re.sub(r"<thead>.*?</tbody>", lambda found: f"[{found[0].count('<tr>') - 1} rows]", held)

    def test_many_ci_jobs_are_folded(self) -> None:
        shown = '<div class="table-wrap"><table><caption class="sr-only">CI jobs</caption>[8 rows]</table></div>'
        more = '<div class="table-wrap"><table><caption class="sr-only">More CI jobs</caption>[{} rows]</table></div>'
        self.assertEqual(self._ci_jobs(0), "")
        self.assertEqual(self._ci_jobs(8), shown)
        for rest, said in ((1, "1 more job"), (2, "2 more jobs")):
            with self.subTest(rest=rest):
                folded = f'<details><summary class="muted">{said}</summary>{more.format(rest)}</details>'
                self.assertEqual(self._ci_jobs(8 + rest), shown + folded)

    def test_the_score_card_says_the_gates_in_place_and_the_extra_credit(self) -> None:
        def chips(found: Score) -> list[str]:
            return re.findall(r'(?:<span class="chip">[^<]*</span>)+', self._document(found))

        static_analysis = gate("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))
        self.assertEqual(
            chips(scored(static_analysis)),
            ['<span class="chip">1 gate in place</span><span class="chip">+25 extra credit</span>'],
        )
        self.assertEqual(
            chips(scored(static_analysis, gate("coverage", FAIL, place(FAIL)))),
            [
                '<span class="chip">1 of 2 gates in place</span>'
                '<span class="chip">+12 extra credit held until 100%</span>'
            ],
        )

    def test_every_matrix_cell_says_its_result_in_words(self) -> None:
        """A cell is a symbol and a colour; a screen reader reads its label (upstream #467)."""
        matrix = self.document.split('<section class="wrap" id="matrix">', 1)[1].split("</section>", 1)[0]
        cells = re.findall(r'<td class="cell s-(\w+)"><a [^>]*aria-label="([^"]*)"', matrix)
        self.assertTrue(cells)
        for status, label in cells:
            self.assertRegex(label, rf"^[\w-]+, .+: {status}: ")
        self.assertEqual(len(cells), matrix.count('<td class="cell'))
        self.assertIn(
            '<td class="none"><span aria-hidden="true">·</span><span class="sr-only">not judged</span>', matrix
        )

    def test_every_table_has_a_caption_and_scoped_headers(self) -> None:
        tables = re.findall(r"<table.*?</table>", self.document, re.DOTALL)
        self.assertTrue(tables)
        for found in tables:
            with self.subTest(table=found[:80]):
                if "<th " in found or "<th>" in found:
                    self.assertRegex(found, r"^<table[^>]*><caption")
                self.assertEqual(re.findall(r"<th(?=[ >])(?![^>]*scope=)[^>]*>", found), [])
        self.assertNotIn("<th></th>", self.document)
        self.assertIn('<th scope="row" class="row">', self.document)

    def test_keyboard_focus_shows_and_motion_can_be_reduced(self) -> None:
        self.assertIn(":focus-visible", self.document)
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.document)
        self.assertIn(".sr-only", self.document)

    def test_a_project_that_could_not_be_read_says_why(self) -> None:
        with temp_project(MIXED) as root:
            context = make_context(root)
            context._extracted = ExtractionError("the CI configuration", ValueError("broken"))
            document = html.render(analyse(context, discover().checks))
        self.assertRegex(document, r"could not be read: .*the CI configuration raised ValueError")
        self.assertNotIn('id="next"', document)


class ProgressViewTests(unittest.TestCase):
    @requires_rich
    def test_the_stages_are_listed_as_they_finish(self) -> None:
        stream = io.StringIO()
        with ProgressView(stream) as view:
            view(Progress(kind="stage", name="the CI jobs", done=False))
            view(Progress(kind="stage", name="the CI jobs", done=True, seconds=0.25, found=12))
            view(Progress(kind="check", name="coverage", done=False, index=3, total=40))
            view(Progress(kind="check", name="coverage", done=True, index=3, total=40))
        output = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", stream.getvalue())
        self.assertIn("Working out what each CI job builds, and on what 12 facts, 0.25 s", output)

    # Two stages begun and done, one of a name the view words itself; then a check begun and done, and the next begun.
    EVENTS = (
        Progress(kind="stage", name="the CI jobs", done=False),
        Progress(kind="stage", name="a new stage", done=False),
        Progress(kind="stage", name="a new stage", done=True, seconds=0.25, found=1),
        Progress(kind="stage", name="the CI jobs", done=True, seconds=0.25, found=1500),
        Progress(kind="check", name="coverage", done=False, index=3, total=40),
        Progress(kind="check", name="coverage", done=True, index=3, total=40),
        Progress(kind="check", name="license", done=False, index=4, total=40),
    )

    @requires_rich
    def test_the_status_says_what_is_under_way_and_a_finished_stage_what_it_found(self) -> None:
        stream = io.StringIO()
        with (
            mock.patch.dict("os.environ", {"TERM": "xterm", "NO_COLOR": ""}),
            mock.patch("rich.status.Status") as status,
            ProgressView(stream) as view,
        ):
            for event in self.EVENTS:
                view(event)
        self.assertEqual(
            [call.args for call in status.return_value.update.call_args_list],
            [
                ("[bold]Working out what each CI job builds, and on what[/]…",),
                ("[bold]a new stage[/]…",),
                ("[bold]Running the checks[/] [dim]3/40[/] coverage",),
                ("[bold]Running the checks[/] [dim]4/40[/] license",),
            ],
        )
        self.assertEqual(
            stream.getvalue(),
            "\x1b[32m✔\x1b[0m a new stage \x1b[2m1 fact, 0.25 s\x1b[0m\n"
            "\x1b[32m✔\x1b[0m Working out what each CI job builds, and on what \x1b[2m1,500 facts, 0.25 s\x1b[0m\n",
        )

    def test_without_rich_it_shows_nothing(self) -> None:
        stream = io.StringIO()
        with mock.patch("emptyproof.views.progress.available", return_value=False), ProgressView(stream) as view:
            view(Progress(kind="stage", name="x", done=True))
        self.assertEqual(stream.getvalue(), "")


class TuiPageTests(unittest.TestCase):
    def test_the_pages_say_what_the_other_views_say(self) -> None:
        analysis = _analysis()
        self.assertRegex(tui.overview(analysis), r"\d+%")
        self.assertIn("Languages and formats", tui.detected(analysis))
        self.assertIn("Next steps", tui.next_steps(analysis))
        report = next(report for report in analysis.reports if report.check.name == "static-analysis")
        self.assertIn("static-analysis", tui.report_page(report))
        self.assertIn("Static analysers find", tui.report_page(report))

    def test_what_was_detected_lists_the_languages_files_units_roles_and_ci_then_how_it_was_read(self) -> None:
        detected, about, rest = tui.detected(_detected_analysis()).partition("\n\n[bold]About the project[/]")
        self.assertEqual((detected, bool(about)), (DETECTED_PAGE, True))
        self.assertTrue(rest.endswith(HOW_IT_WAS_READ), rest[-200:])

    def test_several_units_are_scored_each(self) -> None:
        overview = tui.overview(_units_analysis())
        self.assertIn("By unit", overview)
        self.assertRegex(overview, r"lib +.* 100%")
        self.assertNotIn("By unit", tui.overview(_analysis()))

    def test_the_notes_have_a_page(self) -> None:
        """#686: the TUI lists the notes the other views end with."""
        analysis = _analysis()
        self.assertTrue(analysis.notes)
        page = tui.notes_page(analysis)
        self.assertIn(NOTES_TITLE, page)
        self.assertIn(tui.markup(analysis.notes[0].describe()), page)

    def test_the_facts_are_listed_by_kind_and_searched(self) -> None:
        analysis = _analysis()
        self.assertIn("SourceFile", tui.facts_page(analysis, "SourceFile"))
        self.assertIn("matching", tui.facts_page(analysis, None, "release.py"))
        # The source file, and the repository's files, which list it (upstream #476).
        self.assertIn("2 of", tui.facts_page(analysis, None, "release.py"))

    def test_a_project_that_could_not_be_read_says_why(self) -> None:
        error = ExtractionError("the CI configuration", ValueError("broken"))
        unread = dataclasses.replace(_analysis(), structure=None, error=error)
        self.assertIn(f"could not be read:[/] {tui.markup(error)}", tui.detected(unread))

    def test_the_ci_jobs_are_listed_with_their_os(self) -> None:
        workflow = "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: cmake --build b\n"
        detected = tui.detected(_analysis({**MIXED, ".github/workflows/ci.yml": workflow}))
        self.assertRegex(detected, r"build \[dim\]linux")

    def test_a_result_of_the_whole_project_lists_its_details(self) -> None:
        report = next(report for report in _analysis().reports if report.check.name == "ci-present")
        page = tui.report_page(dataclasses.replace(report, result=Result.failed("none", "detail one")))
        self.assertIn("[dim]detail one[/]", page)

    def test_with_nothing_lost_the_losses_page_says_so_and_lists_code_named_apart(self) -> None:
        page = tui.losses_page(_named_analysis())
        self.assertTrue(page.startswith("No points are lost."), page)
        self.assertIn("auxiliary: tools (a generator)", page)

    def test_each_next_step_says_its_points_once(self) -> None:
        page = tui.next_steps(_analysis())
        self.assertRegex(page, r"\[bold green\]\+ *[\d.]+\[/\]  [\w-]+")
        self.assertNotRegex(page, r"\+[\d.]+ points")

    def test_with_nothing_left_to_do_the_next_steps_say_so(self) -> None:
        analysis = _analysis()
        score = analysis.score
        self.assertIsNotNone(score)
        # Asserted not None above.
        done = dataclasses.replace(analysis, score=dataclasses.replace(score, next_steps=()))  # type: ignore[type-var]
        self.assertEqual(tui.next_steps(done), "Every quality gate that applies is in place.")

    def test_only_the_first_facts_are_listed(self) -> None:
        with mock.patch.object(tui, "FACTS_SHOWN", 2):
            page = tui.facts_page(_analysis(), None)
        self.assertIn("more; search to narrow them", page)
        self.assertEqual(page.count("\n  [dim]"), 2)

    def test_markup_in_the_project_s_text_is_escaped(self) -> None:
        self.assertEqual(tui.markup("[bold]x"), r"\[bold]x")

    def test_without_textual_the_option_says_how_to_get_it(self) -> None:
        with mock.patch.object(tui, "available", return_value=False), mock.patch.object(tui, "build_app"):
            code, _, errors = run_cli("--tui", str(FIXTURES / "bare_python"))
        self.assertEqual(code, EXIT_USAGE)
        self.assertEqual(errors, "emptyproof: error: --tui needs textual: pip install emptyproof[tui]\n")


@contextlib.asynccontextmanager
async def _analysed_tui() -> AsyncIterator[tuple[Any, Any]]:
    """The TUI on MIXED, and its pilot, once the analysis is read."""
    with temp_project(MIXED) as root:
        app = tui.build_app(make_context(root), discover().checks)
        async with app.run_test() as pilot:
            for _ in range(100):
                await pilot.pause(0.05)
                if app.analysis is not None:  # type: ignore[attr-defined]  # the app under test is the validator's
                    break
            yield app, pilot


async def _drive_tui() -> list[str]:
    """Run the TUI on MIXED: wait for the analysis, search the facts, open what was detected, then five pages."""
    async with _analysed_tui() as (app, pilot):
        seen = [str(app.sub_title)]
        await pilot.press("slash", *"release")
        await pilot.pause(0.1)
        seen.append(str(app.query_one("#pane").render()))
        await pilot.press("escape", "down", "down", "enter")
        await pilot.pause(0.1)
        seen.append(str(app.query_one("#pane").render()))
        analysis = app.analysis
        report = next(report for report in analysis.reports if report.check.name == "static-analysis")
        notes = next(node for node in app.query_one("#nav").root.children if node.data == ("notes", None))
        seen.append(str(notes.label))
        pages = (("facts", "SourceFile"), ("next", None), ("report", report), ("language", "Python"), ("unit", "."))
        for page, value in (*pages, notes.data):
            app._page(page, value)
            seen.append(str(app.query_one("#pane").render()))
        await pilot.press("q")
        return seen


async def _searched_tui() -> tuple[list[object], str, str]:
    """On MIXED: whether the search shows (and its placeholder) before /, after it and after escape; then, with `main`
    searched, a facts page opened from the tree and the page / shows from the overview."""
    async with _analysed_tui() as (app, pilot):
        search: Any = app.query_one("#search")
        tree: Any = app.query_one("#nav")
        nodes = {node.data: node for node in _nodes(tree.root)}

        async def select(data: tuple[str, object]) -> str:
            tree.select_node(nodes[data])
            await pilot.pause(0.1)
            return str(app.query_one("#pane").render())

        states: list[object] = [search.display, search.placeholder]
        await select(("facts", "SourceFile"))
        await pilot.press("slash")
        states.append(search.display)
        await pilot.press(*"main", "escape")
        await pilot.pause(0.1)
        states.append(search.display)
        opened = await select(("facts", "SourceFile"))
        await select(("overview", None))
        await pilot.press("slash")
        await pilot.pause(0.1)
        searched = str(app.query_one("#pane").render())
        await pilot.press("q")
    return states, opened, searched


def _nodes(node: Any) -> Iterator[Any]:
    yield node
    for child in node.children:
        yield from _nodes(child)


# Stages starting and done (of one fact and of more), then checks starting and done (the only one of a run, and the
# first and the last of 40).
_LOADING_EVENTS = (
    Progress(kind="stage", name="one", done=False),
    Progress(kind="stage", name="one", done=True, seconds=0.25, found=1),
    Progress(kind="stage", name="the CI jobs", done=True, seconds=0.25, found=1500),
    Progress(kind="check", name="only", done=True, index=1, total=1),
    Progress(kind="check", name="first", done=True, index=1, total=40),
    Progress(kind="check", name="last", done=False, index=40, total=40),
    Progress(kind="check", name="last", done=True, index=40, total=40),
)


async def _loading_log() -> tuple[list[str], list[bool], bool, str]:
    """Run the TUI on an analysis that reports `_LOADING_EVENTS`: the loading log's lines, whether the main view showed
    while it loaded, whether the log wraps, and the project's root."""
    found = _analysis(MIXED)

    shown: list[bool] = []

    def reported(*_: object, progress: Any) -> Analysis:
        shown.append(app.query_one("#main").display)
        for event in _LOADING_EVENTS:
            progress(event)
        return found

    with temp_project(MIXED) as root, mock.patch("emptyproof.views.tui_app.analyse", reported):
        app = tui.build_app(make_context(root), discover().checks)
        async with app.run_test() as pilot:
            for _ in range(100):
                await pilot.pause(0.05)
                if app.analysis is not None:  # type: ignore[attr-defined]  # the app under test is the validator's
                    break
            # #loading is the log widget.
            log: Any = app.query_one("#loading")
            logged = [line.text.rstrip() for line in log.lines]
            await pilot.press("q")
    return logged, shown, log.wrap, str(root)


async def _help_screen() -> tuple[str, str, str]:
    """Run the TUI on MIXED, open the help with ?, then close it with escape: the top screen each time."""
    async with _analysed_tui() as (app, pilot):
        await pilot.press("question_mark")
        await pilot.pause(0.1)
        shown, text = type(app.screen).__name__, str(app.screen.query_one("#help").render())
        await pilot.press("escape")
        await pilot.pause(0.1)
        after = type(app.screen).__name__
        await pilot.press("q")
        return shown, text, after


async def _arrow_keys() -> list[bool]:
    """Walk the TUI's tree with arrow keys: Left collapses or goes to the parent, Right expands or enters."""
    async with _analysed_tui() as (app, pilot):
        tree = app.query_one("#nav")
        seen = [tree.root.is_expanded]
        await pilot.press("left")
        seen.append(tree.root.is_expanded)
        await pilot.press("right")
        seen.append(tree.root.is_expanded)
        await pilot.press("right")
        seen.append(tree.cursor_node is tree.root.children[0])
        await pilot.press("right")  # a leaf: nowhere further to go
        seen.append(tree.cursor_node is tree.root.children[0])
        await pilot.press("left")
        seen.append(tree.cursor_node is tree.root)
        await pilot.press("q")
        return seen


async def _lone_tree(*keys: str, show_root: bool = True) -> Any:
    """A navigation tree of its root alone, expanded, after the keys are pressed."""
    from textual.app import App, ComposeResult

    from emptyproof.views.tui_app import NavTree

    class _One(App[None]):
        def compose(self) -> ComposeResult:
            tree: NavTree = NavTree("root", id="nav")
            tree.show_root = show_root
            tree.root.expand()
            yield tree

    app = _One()
    async with app.run_test() as pilot:
        tree = app.query_one("#nav", NavTree)
        tree.focus()
        await pilot.press(*keys)
        return tree


async def _results_without_skipped() -> list[str]:
    """The results branches of a run in which every check applied."""
    from textual.widgets import Tree

    from emptyproof.views.tui_app import _add_results

    analysis = _analysis()
    applied = dataclasses.replace(analysis, reports=tuple(r for r in analysis.reports if not common.is_skipped(r)))
    tree: Tree[Any] = Tree("results")
    _add_results(tree.root, applied)
    return [str(node.label) for node in tree.root.children]


@requires_textual
class TuiAppTests(unittest.TestCase):
    def test_right_on_an_empty_branch_stays(self) -> None:
        tree = asyncio.run(_lone_tree("right"))
        self.assertIs(tree.cursor_node, tree.root)

    def test_left_on_a_collapsed_root_stays(self) -> None:
        tree = asyncio.run(_lone_tree("left", "left"))
        self.assertIs(tree.cursor_node, tree.root)
        self.assertFalse(tree.root.is_expanded)

    def test_the_arrow_keys_do_nothing_with_no_node_under_the_cursor(self) -> None:
        tree = asyncio.run(_lone_tree("right", "left", show_root=False))
        self.assertIsNone(tree.cursor_node)
        self.assertTrue(tree.root.is_expanded)

    def test_with_every_check_applied_there_is_no_not_applicable_branch(self) -> None:
        labels = asyncio.run(_results_without_skipped())
        self.assertTrue(labels)
        self.assertFalse([label for label in labels if label.startswith("Not applicable")])

    def test_arrow_keys_collapse_expand_and_move(self) -> None:
        self.assertEqual(asyncio.run(_arrow_keys()), [True, False, True, True, True, True])

    def test_question_mark_shows_every_key_and_escape_closes_it(self) -> None:
        """The help screen (upstream #467) lists every key the app and its tree are bound to."""
        from textual.binding import Binding

        from emptyproof.views.tui_app import NavTree, Validator

        shown, text, after = asyncio.run(_help_screen())
        self.assertEqual((shown, after), ("HelpScreen", "Screen"))
        for binding in [*Validator.BINDINGS, *NavTree.BINDINGS]:
            key = binding.key if isinstance(binding, Binding) else binding[0]
            with self.subTest(key=key):
                self.assertIn(tui.KEY_NAMES.get(key, key), text)
        for found in ("up", "down", "enter"):
            self.assertIn(tui.KEY_NAMES[found], text)

    def test_the_loading_log_names_the_project_then_counts_the_facts_and_the_checks(self) -> None:
        logged, shown, wraps, root = asyncio.run(_loading_log())
        # Long lines wrap, and the main view shows only once the analysis is read.
        self.assertEqual((logged[0], shown, wraps), (f"Reading {root}", [False], True))
        self.assertEqual(
            logged[1:],
            [
                "✔ one 1 fact, 0.25 s",
                "✔ Working out what each CI job builds, and on what 1,500 facts, 0.25 s",
                "✔ Ran 1 check",
                "✔ Ran 40 checks",
            ],
        )

    def test_slash_shows_the_search_over_the_facts_of_the_kind_last_opened_and_escape_hides_it(self) -> None:
        states, opened, searched = asyncio.run(_searched_tui())
        self.assertEqual(states, [False, "Search the facts…", True, False])
        for page in (opened, searched):
            self.assertRegex(page, r"^SourceFile: \d+ of \d+ matching main\n")

    def test_it_reads_the_project_then_browses_it(self) -> None:
        title, facts, detected, notes, kind, steps, report, language, unit, noted = asyncio.run(_drive_tui())
        self.assertRegex(title, r"\d+% · \d+ of \d+ gates in place")
        self.assertIn("release", facts)
        self.assertIn("Languages and formats", detected)
        self.assertIn("SourceFile", kind)
        self.assertIn("Next steps", steps)
        self.assertIn("Static analysers find", report)
        self.assertIn("scripts/", language)
        self.assertIn("Each check, by language", unit)
        self.assertRegex(notes, rf"^{NOTES_TITLE} \d+$")
        self.assertIn(NOTES_TITLE, noted)

    def test_its_exit_code_is_the_app_s_or_0(self) -> None:
        app = mock.Mock()
        app.run.return_value = None
        context, checks = make_context(FIXTURES / "bare_python"), discover().checks[:1]
        with mock.patch.object(tui, "build_app", return_value=app) as built:
            self.assertEqual(tui.run(context, checks), 0)
        built.assert_called_once_with(context, checks)


class CliTests(unittest.TestCase):
    def test_html_writes_the_report_beside_any_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.html"
            code, output, _ = run_cli("--html", str(path), "--format", "json", str(FIXTURES / "bare_python"))
            self.assertEqual(code, EXIT_FAILURE)
            self.assertIsInstance(json_output(output, "results"), list)
            self.assertTrue(path.read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))

    def test_markdown_leads_with_the_score_when_asked(self) -> None:
        _, output, _ = run_cli("--format", "markdown", "--score", str(FIXTURES / "bare_python"))
        self.assertRegex(output, r"## Score\n\n\*\*\d+%\*\* · \d+ of \d+ gates in place")
        self.assertLess(output.index("## Score"), output.index("## Results by ecosystem"))

    def test_format_html_prints_the_report(self) -> None:
        _, output, _ = run_cli("--format", "html", str(FIXTURES / "bare_python"))
        self.assertTrue(output.startswith("<!DOCTYPE html>"))

    @requires_rich
    def test_verbose_shows_every_detail_in_the_console(self) -> None:
        _, output, _ = run_cli("--color", "always", "--verbose", str(FIXTURES / "well_configured_cpp"))
        self.assertIn(NOTES_TITLE, output)

    @requires_rich
    def test_progress_is_shown_on_a_terminal_s_stderr_only(self) -> None:
        from argparse import Namespace

        from emptyproof.cli import _progress

        shown = Namespace(tui=False, color="auto")
        with mock.patch("sys.stderr") as stderr:
            stderr.isatty.return_value = True
            self.assertIsInstance(_progress(shown), ProgressView)
            self.assertNotIsInstance(_progress(Namespace(tui=False, color="never")), ProgressView)
            self.assertNotIsInstance(_progress(Namespace(tui=True, color="auto")), ProgressView)
            stderr.isatty.return_value = False
            self.assertNotIsInstance(_progress(shown), ProgressView)


# A colour, set in the foreground or the background (rich's bold and dim are not colours).
COLOUR = re.compile(r"\x1b\[[0-9;]*(?:3[0-9]|4[0-9]|9[0-7]|10[0-7])(?:;[0-9;]*)?m")


@requires_rich
class TerminalTests(unittest.TestCase):
    """The console report in a narrow terminal and without colour (upstream #467): nothing told by colour alone."""

    def _console(self, **environment: str) -> str:
        with mock.patch.dict("os.environ", environment):
            _, output, _ = run_cli("--color", "always", "--score", str(FIXTURES / "bare_python"))
        return output

    def test_forty_columns_hold_every_line(self) -> None:
        output = re.sub(r"\x1b\[[0-9;]*m", "", self._console(COLUMNS="40"))
        self.assertIn("Score", output)
        self.assertEqual([line for line in output.splitlines() if len(line) > 40], [])

    def test_without_colour_the_bars_and_statuses_say_it_in_shapes_and_words(self) -> None:
        output = self._console(NO_COLOR="1", COLUMNS="120")
        self.assertIsNone(COLOUR.search(output))
        bars = re.findall(r"[█░]{20,}", output)
        self.assertTrue(bars)
        self.assertTrue(any("░" in bar for bar in bars))  # what is not filled is drawn too
        plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
        self.assertRegex(plain, r"✘ FAIL +\S")
        self.assertRegex(plain, r"✔ PASS +\S")

    def test_the_statuses_say_their_word_in_colour_too(self) -> None:
        output = re.sub(r"\x1b\[[0-9;]*m", "", self._console(COLUMNS="120"))
        self.assertRegex(output, r"✘ FAIL +\S")
        self.assertNotIn("░", output)  # rich draws its own bars when it has colour

    def test_no_color_alone_gives_the_plain_text(self) -> None:
        with mock.patch.dict("os.environ", {"NO_COLOR": "1", "COLUMNS": "40"}):
            _, output, _ = run_cli("--score", str(FIXTURES / "bare_python"), terminal=True)
        self.assertNotIn("\x1b[", output)
        self.assertIn("[FAIL]", output)


if __name__ == "__main__":
    unittest.main()


class AboutRowTests(unittest.TestCase):
    """An unjudged row names its subject only when it adds to its group (upstream #549): `CI`, not `CI (the CI)`."""

    def _rows(self, *details: tuple[str, str]) -> list[tuple[str, str]]:
        from emptyproof.about.detail import Detail

        found = tuple(Detail(group=group, subject=subject, text="t") for group, subject in details)
        return common.about_rows(dataclasses.replace(_analysis(), about=found))

    def test_a_subject_that_repeats_its_group_is_left_out(self) -> None:
        self.assertEqual(self._rows(("CI", "the CI")), [("CI", "t")])

    def test_any_other_subject_is_named(self) -> None:
        self.assertEqual(self._rows(("Size", "C")), [("Size (C)", "t")])


class GlossaryTests(unittest.TestCase):
    """The HTML report defines its terms (upstream #549): a glossary on the score card, linked from first use."""

    def test_each_term_is_defined_and_linked_at_its_first_use(self) -> None:
        page = html.render(_analysis())
        for term, _ in html.GLOSSARY:
            anchor = html.term_anchor(term)
            with self.subTest(term=term):
                self.assertIn(f'<dt id="{anchor}">', page)
                self.assertIn(f'href="#{anchor}"', page)


class DenseHtmlTests(unittest.TestCase):
    """Readable HTML prose (upstream #549): lines of at most 75 characters, details past two folded, slots as lists."""

    def test_prose_is_at_most_75_characters_wide(self) -> None:
        self.assertIn("max-width: 75ch", html.render(_analysis()))

    def test_details_past_the_first_two_are_folded(self) -> None:
        report = Report(
            check=Check(name="x", description="x", run=lambda _: Result.passed("")),
            result=Result.failed("m", "one", "two", "three", "four"),
        )
        found = html._places_table(_analysis(), report)
        self.assertIn('<li>one</li><li>two</li></ul><details><summary class="muted">2 more</summary>', found)
        self.assertIn("<li>three</li><li>four</li>", found)

    def test_two_details_are_not_folded(self) -> None:
        report = Report(
            check=Check(name="x", description="x", run=lambda _: Result.passed("")),
            result=Result.failed("m", "one", "two"),
        )
        self.assertNotIn("<details>", html._places_table(_analysis(), report))

    def test_each_cause_lists_its_slots(self) -> None:
        page = html.render(_analysis())
        lost = page[page.index('id="lost"') : page.index('id="next"')]
        self.assertIn('<ul class="slots"><li>', lost)
        self.assertNotIn("<br>static-analysis", lost)


class CodeMarkTests(unittest.TestCase):
    """A detail's Markdown `code` shows as code in HTML and plain in text (upstream #549)."""

    REPORT = Report(
        check=Check(name="x", description="x", run=lambda _: Result.passed("")),
        result=Result.failed("m", "add a step `uses: ./`"),
    )

    def test_the_text_report_drops_the_marks(self) -> None:
        self.assertIn("    add a step uses: ./", text.report_lines([self.REPORT]))

    def test_the_html_report_shows_code(self) -> None:
        self.assertIn("<li>add a step <code>uses: ./</code></li>", html._places_table(_analysis(), self.REPORT))

    def test_the_tui_drops_the_marks(self) -> None:
        self.assertIn("add a step uses: ./", tui.report_page(self.REPORT))


async def _shown(files: dict[str, str]) -> Any:
    """The app after it shows a project of `files`: its tree, title, panes and the analysis shown."""
    from textual.widgets import Static, Tree

    from emptyproof.views.tui_app import Validator

    with temp_project(files) as root:
        app = Validator(make_context(root), discover().checks)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            tree = app.query_one("#nav", Tree)
            nodes = [(str(node.label), node.data, node.is_expanded) for node in (tree.root, *tree.root.children)]
            leaves = {
                str(branch.label): [(str(leaf.label), leaf.data) for leaf in branch.children]
                for branch in tree.root.children
                if branch.data and branch.data[0] in ("detected", "facts") and branch.children
            }
            shown = (app.query_one("#loading").display, app.query_one("#main").display, tree.has_focus)
            pane = str(app.query_one("#pane", Static).render())
            return app.analysis, app.sub_title, nodes, leaves, shown, pane


def _mixed_tree(name: str, notes: int, facts: int) -> list[tuple[str, tuple[str, None], bool]]:
    """MIXED's tree: the project, then each page, Results open."""
    return [
        (name, ("overview", None), True),
        ("Overview", ("overview", None), False),
        ("What was detected", ("detected", None), False),
        ("Results", ("overview", None), True),
        ("By language", ("detected", None), False),
        ("By unit 1", ("detected", None), False),
        ("Where points are lost", ("lost", None), False),
        ("Next steps", ("next", None), False),
        (f"{NOTES_TITLE} {notes}", ("notes", None), False),
        (f"Facts {facts:,}", ("facts", None), False),
    ]


@requires_textual
class TuiShownTests(unittest.TestCase):
    def test_the_tree_lists_each_page_and_the_title_the_score(self) -> None:
        silent = LanguageView(language="Typst", files="1 file (10%)", places=(), results=())
        found = language_views
        with (
            mock.patch("emptyproof.views.tui_app.language_views", lambda analysis: [*found(analysis), silent]),
            mock.patch("emptyproof.views.tui_app.fact_kinds", return_value=[("SourceFile", 12345)]),
        ):
            analysis, title, nodes, leaves, shown, pane = asyncio.run(_shown(MIXED))
        self.assertIsNotNone(analysis)
        name = analysis.display_name if analysis else ""
        self.assertEqual(title, analysis.score.summary() if analysis and analysis.score else None)
        self.assertEqual(shown, (False, True, True))
        self.assertTrue(pane.startswith(f"{name}  "), pane)
        facts = len(analysis.facts.all) if analysis else 0
        notes = len(analysis.notes) if analysis else 0
        self.assertGreater(notes, 0)
        self.assertEqual(nodes, _mixed_tree(name, notes, facts))
        self.assertEqual(
            leaves,
            {
                "By language": [
                    ("✘ C++ 2 files (50%)", ("language", "C++")),
                    ("✘ CMake 1 file (25%)", ("language", "CMake")),
                    ("✘ Python 1 file (25%)", ("language", "Python")),
                    ("Typst 1 file (10%)", ("language", "Typst")),
                ],
                "By unit 1": [("✘ the root", ("unit", "."))],
                f"Facts {facts:,}": [("SourceFile 12,345", ("facts", "SourceFile"))],
            },
        )

    def test_without_a_score_the_title_is_the_project_and_unjudged_units_are_unmarked(self) -> None:
        from emptyproof.views import tui_app

        def unscored(*args: Any, **kwargs: Any) -> Any:
            return dataclasses.replace(analyse(*args, **kwargs), score=None)

        def unjudged(analysis: Any) -> list[Any]:
            return [dataclasses.replace(view, results=()) for view in common.unit_views(analysis)]

        with mock.patch.object(tui_app, "analyse", unscored), mock.patch.object(tui_app, "unit_views", unjudged):
            analysis, title, _, leaves, _, _ = asyncio.run(_shown(MIXED))
        self.assertEqual(title, analysis.display_name if analysis else None)
        self.assertEqual(leaves["By unit 1"], [("the root", ("unit", "."))])


async def _paged(files: dict[str, str]) -> list[str]:
    """The pane as the user opens "Where points are lost", searches, opens a kind of fact, then clears the search."""
    from textual.widgets import Input

    from emptyproof.views.tui_app import NavTree, Pane, Validator

    with temp_project(files) as root:
        app = Validator(make_context(root), discover().checks)
        async with app.run_test() as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            tree, pane, search, shown = app.query_one(NavTree), app.query_one(Pane), app.query_one(Input), []
            nodes = [node for branch in tree.root.children for node in (branch, *branch.children)]
            tree.select_node(next(node for node in nodes if node.data == ("lost", None)))
            await pilot.pause()
            shown.append(str(pane.render()))
            search.value = "src"
            tree.select_node(next(node for node in nodes if node.data == ("facts", "SourceFile")))
            await pilot.pause()
            shown.append(str(pane.render()))
            search.value = ""
            await pilot.pause()
            shown.append(str(pane.render()))
            return shown


@requires_textual
class TuiNavigationTests(unittest.TestCase):
    def test_each_page_is_the_one_selected_and_a_kind_of_fact_stays_while_searching(self) -> None:
        from emptyproof.views import tui_app

        def facts(analysis: Any, kind: str | None, search: str = "") -> str:
            return f"facts of {kind} matching {search!r}"

        with (
            mock.patch.object(tui_app, "facts_page", facts),
            mock.patch.object(tui_app, "losses_page", lambda analysis: "points lost"),
        ):
            shown = asyncio.run(_paged(MIXED))
        self.assertEqual(
            shown, ["points lost", "facts of SourceFile matching 'src'", "facts of SourceFile matching ''"]
        )
