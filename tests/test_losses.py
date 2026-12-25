"""Where a score loses its points (upstream #295): each slot's shortfall by cause, so the report says what to fix."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import Any, ClassVar

from project_validator.analysis import Analysis, analyse
from project_validator.core import Placed, Result, Status, adding, lost, merged, scaled, status_of
from project_validator.losses import CAUSES, in_points, losses
from project_validator.plugins import discover
from project_validator.score import CORE, Cell, Score, score
from project_validator.strength import COVERED
from tests.support import github_job, make_context, requires_rich, temp_project
from tests.test_score import place, report

PASS, WARN, FAIL, UNKNOWN = Status.PASS, Status.WARN, Status.FAIL, Status.UNKNOWN


def _by_cause(scored: Score) -> dict[str, float]:
    return {found.cause: round(found.points, 6) for found in losses(scored)}


class CellLacksTests(unittest.TestCase):
    """One slot's shortfall by cause: what is short of the bar, then what its tool's strength leaves."""

    def _lacks(self, status: Status, fields: dict[str, Any]) -> dict[str, float]:
        cell = Cell(check="static-analysis", ecosystem="C++", unit=".", tier=CORE, status=status, tools=("t",))
        cell = replace(cell, **fields)
        return {cause: round(slots / cell.weight, 6) for cause, slots in cell.lacks()}

    def test_each_status_splits_what_it_lacks_between_its_causes(self) -> None:
        cases: list[tuple[Status, dict[str, Any], dict[str, float]]] = [
            (UNKNOWN, {"floor": 0.5, "strengths": (0.8,)}, {"unknown": 0.5, "turned-off": 0.1}),
            (FAIL, {"floor": 0.6, "strengths": (0.8,)}, {"reach": 0.4, "turned-off": 0.12}),
            (
                WARN,
                {"share": 0.5, "strengths": (0.8,), "causes": ("core-only",)},
                {"core-only": 0.25, "reach": 0.5, "turned-off": 0.05},
            ),
            # A tool counts for its strength alone, below `COVERED` too (#930).
            (PASS, {"strengths": (COVERED,)}, {"turned-off": 0.5}),
            # A warning gated before merge on half its code: the rest warns, after merge.
            (WARN, {"floor": 0.5, "causes": ("after-merge",)}, {"after-merge": 0.25}),
        ]
        for status, fields, expected in cases:
            with self.subTest(status=status, fields=fields):
                self.assertEqual(self._lacks(status, fields), expected)

    def test_a_skipped_result_fills_nothing(self) -> None:
        self.assertEqual(Result.skipped("").fill, 0.0)


class HistogramTests(unittest.TestCase):
    """A result's lines by cause (#930)."""

    def test_a_failure_or_unknown_s_floor_is_lines_that_pass(self) -> None:
        failed = Result(status=FAIL, message="", floor=0.6)
        self.assertEqual(failed.histogram, (((), 0.6), (("absent",), 0.4)))
        unknown = Result(status=UNKNOWN, message="", floor=0.25)
        self.assertEqual(unknown.histogram, (((), 0.25), (("unknown",), 0.75)))

    def test_lines_not_known_fill_nothing_whatever_holds_them(self) -> None:
        self.assertEqual(Result(status=UNKNOWN, message="", floor=0.25, causes=("core-only",)).fill, 0.25)


class LinesTests(unittest.TestCase):
    """A result that knows its lines by cause carries them instead of a share and a floor (#937)."""

    LINES = (((), 0.5), (("after-merge",), 0.25), (("absent",), 0.25))

    def test_details_added_keep_the_share_and_the_floor(self) -> None:
        found = Result(status=FAIL, message="", share=0.75, floor=0.5).with_details("x")
        self.assertEqual((found.share, found.floor, found.details), (0.75, 0.5, ("x",)))

    def test_its_lines_are_its_histogram(self) -> None:
        found = Result(status=FAIL, message="", lines=self.LINES)
        self.assertEqual(found.histogram, self.LINES)
        self.assertEqual(found.fill, 0.625)
        self.assertEqual(found.with_details("x").histogram, self.LINES)

    def test_lines_refuse_a_share_a_floor_and_a_status_they_do_not_give(self) -> None:
        for changed, said in (
            ({"floor": 0.5}, "lines replace the share and floor"),
            ({"share": 0.5}, "lines replace the share and floor"),
            ({"status": PASS}, r"PASS for lines of WARN"),
        ):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, said):
                replace(Result(status=FAIL, message="", lines=self.LINES), **changed)
        with self.assertRaisesRegex(ValueError, "FAIL for lines of WARN"):
            Result(status=FAIL, message="", lines=(((), 0.5), (("after-merge",), 0.5)))
        # A warning that reaches part of its code keeps its absent lines.
        self.assertIs(
            replace(Result(status=FAIL, message="", lines=self.LINES), status=WARN, causes=("after-merge",)).status,
            WARN,
        )
        # An unknown's status is the worst by severity, not by name; a pass may reach none of its lines.
        self.assertIs(
            Result(status=UNKNOWN, message="", lines=((("after-merge",), 0.5), (("unknown",), 0.5))).status, UNKNOWN
        )
        self.assertIs(Result(status=PASS, message="", lines=((("absent",), 1.0),)).status, PASS)
        with self.assertRaisesRegex(ValueError, "lines add up to 0.75"):
            Result(status=FAIL, message="", lines=(*self.LINES[1:], ((), 0.25)))
        with self.assertRaisesRegex(ValueError, "lines add up to 1.5"):
            Result(status=FAIL, message="", lines=(*self.LINES, ((), 0.5)))

    def test_histograms_scale_merge_lose_and_gain_a_cause(self) -> None:
        self.assertEqual(scaled(self.LINES, 0.5), (((), 0.25), (("after-merge",), 0.125), (("absent",), 0.125)))
        self.assertEqual(merged((((), 0.5),), (((), 0.25), (("absent",), 0.25))), (((), 0.75), (("absent",), 0.25)))
        self.assertEqual(lost(self.LINES, 0.5), (((), 0.25), (("after-merge",), 0.125), (("absent",), 0.625)))
        self.assertEqual(lost(self.LINES, 1.0), self.LINES)
        self.assertEqual(lost((((), 1.0),), 1.0), (((), 1.0),))  # nothing lost: no absent line
        self.assertEqual(
            adding(self.LINES, "core-only"),
            ((("core-only",), 0.5), (("core-only", "after-merge"), 0.25), (("absent",), 0.25)),  # the new cause first
        )
        self.assertEqual(adding(((("core-only",), 1.0),), "core-only"), ((("core-only",), 1.0),))
        self.assertEqual(scaled(self.LINES, 0.0), ())


class CauseRuleTests(unittest.TestCase):
    """A result's causes agree with its status (#931)."""

    def test_a_line_s_status_is_its_worst_cause_s(self) -> None:
        self.assertIs(status_of(("after-merge", "absent")), FAIL)
        self.assertIs(status_of(("unknown", "after-merge")), UNKNOWN)
        self.assertIs(status_of(()), PASS)

    def test_a_warning_without_a_cause_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "a WARN names its causes .*'short'"):
            Result(status=WARN, message="short")

    def test_a_status_its_causes_do_not_give_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, r"for causes \('absent',\) \(.*FAIL.*\): 'short'"):
            Result(status=WARN, message="short", causes=("absent",))

    def test_a_cause_the_ledger_books_is_no_line_s_cause(self) -> None:
        with self.assertRaisesRegex(ValueError, "'reach' is booked by the ledger"):
            status_of(("reach",))


class LossesTests(unittest.TestCase):
    def test_each_status_loses_to_its_own_cause(self) -> None:
        scored = score(
            [
                report("code-formatting", PASS, place(PASS, "clang-format")),
                report("static-analysis", FAIL, place(FAIL)),
                report("coverage", UNKNOWN, place(UNKNOWN)),
                report("tests-run", WARN, place(WARN, "ctest")),
            ]
        )
        # Of 6.5 slots by their priorities: 2 absent, 2 unknown and half of tests-run's 2 core but not the rest.
        self.assertEqual(_by_cause(scored), {"absent": 30.769231, "unknown": 30.769231, "core-only": 15.384615})

    def test_the_causes_add_up_to_what_the_score_lacks(self) -> None:
        partial = Placed(ecosystem="C++", unit=".", result=Result(status=PASS, message="", share=0.5), tools=("gcovr",))
        scored = score(
            [
                report("static-analysis", PASS, place(PASS, "clang-tidy")),
                report("coverage", PASS, partial),
                report("tests-run", FAIL, place(FAIL)),
            ],
            strengths={"clang-tidy": 0.8},
        )
        self.assertAlmostEqual(sum(found.points for found in losses(scored)), 100.0 - scored.base)
        self.assertEqual(_by_cause(scored), {"absent": 33.333333, "reach": 16.666667, "turned-off": 6.666667})  # of 6

    def test_a_tool_that_misses_code_fails_but_keeps_what_it_reaches(self) -> None:
        """Missed code fails the slot, but it fills the reached share, as if the missed code were a failing unit."""
        missed = Result(status=FAIL, message="", share=0.75, floor=0.75)
        scored = score(
            [report("static-analysis", FAIL, Placed(ecosystem="C++", unit=".", result=missed, tools=("clang-tidy",)))]
        )
        self.assertAlmostEqual(scored.base, 75.0)
        self.assertEqual(_by_cause(scored), {"reach": 25.0})

    def test_lines_known_by_cause_are_booked_each_under_its_own(self) -> None:
        """Half gated before merge, a quarter only after merge, a quarter reached by no run (#937)."""
        lines = (((), 0.5), (("after-merge",), 0.25), (("absent",), 0.25))
        found = Result(status=FAIL, message="", lines=lines)
        scored = score([report("static-analysis", FAIL, replace(place(FAIL, "ruff"), result=found))])
        [cell] = scored.cells
        self.assertEqual(cell.histogram, lines)
        self.assertAlmostEqual(scored.base, 62.5)
        self.assertEqual(_by_cause(scored), {"after-merge": 12.5, "reach": 25.0})

    def test_a_tool_turned_off_below_half_loses_what_is_turned_off(self) -> None:
        """No cliff (#930): a tool at 0.4 loses 0.6 of its slot to what is turned off."""
        scored = score([report("static-analysis", PASS, place(PASS, "clang-tidy"))], strengths={"clang-tidy": 0.4})
        self.assertEqual(_by_cause(scored), {"turned-off": 60.0})

    def test_what_weakens_a_tool_is_split_between_its_configuration_and_the_comments(self) -> None:
        scored = score(
            [report("static-analysis", PASS, place(PASS, "clang-tidy"))],
            strengths={"clang-tidy": 0.7},
            weakened={"clang-tidy": (0.25, 0.05)},
        )
        [found] = losses(scored)
        [slot] = found.slots
        self.assertEqual(
            slot.detail, "clang-tidy at 0.7: 0.25 turned off in its configuration, 0.05 by comments in the code"
        )

    def test_small_losses_and_costs_are_not_rounded_away(self) -> None:
        scored = score(
            [report("static-analysis", PASS, place(PASS, "ruff check"))],
            strengths={"ruff check": 0.9975},
            weakened={"ruff check": (0.0, 0.0025)},
        )
        [found] = losses(scored)
        self.assertEqual(
            found.slots[0].describe(),
            "static-analysis (C++): 0.25 points; ruff check at 0.998: 0 turned off in its configuration, "
            "0.0025 by comments in the code",
        )
        self.assertEqual([in_points(value) for value in (12.4, 3.25, 0.25, 0.004)], ["12", "3.2", "0.25", "<0.01"])

    def test_a_defect_the_validator_found_is_its_own_cause(self) -> None:
        scored = score([report("large-files", FAIL, place(FAIL, ecosystem=""))])
        self.assertEqual(_by_cause(scored), {"found": 100.0})
        part = Placed(ecosystem="", unit=".", result=Result(status=FAIL, message="", floor=0.75))
        self.assertEqual(_by_cause(score([report("large-files", FAIL, part)])), {"found": 25.0})  # its items (#933)

    def test_causes_and_their_slots_come_heaviest_first(self) -> None:
        scored = score(
            [
                report("static-analysis", FAIL, place(FAIL), place(FAIL, ecosystem="Python")),
                report("coverage", UNKNOWN, place(UNKNOWN)),
            ],
            sizes={("C++", "."): 0.9, ("Python", "."): 0.1},
        )
        found = losses(scored)
        self.assertEqual([each.cause for each in found], ["absent", "unknown"])
        self.assertEqual([slot.where for slot in found[0].slots], ["C++", "Python"])

    def test_a_full_score_loses_nothing(self) -> None:
        self.assertEqual(losses(score([report("license", PASS, place(PASS, ecosystem=""))])), ())

    def test_every_cause_says_what_to_correct(self) -> None:
        causes = {"after-merge", "labelled-pr", "alert-threshold", "unproven", "report-only", "by-hand", "cant-fail"}
        causes |= {
            "absent",
            "no-core",
            "core-only",
            "turned-down",
            "line-coverage",
            "off-repo-rules",
            "weaker-tool",
            "fix-mode",
        }
        causes |= {"new-findings-only", "fuzz-only-sanitizer", "unknown", "reach", "turned-off", "found"}
        self.assertEqual(set(CAUSES), causes)
        for cause, (title, correct) in CAUSES.items():
            with self.subTest(cause=cause):
                self.assertTrue(title and correct)

    def test_a_warning_held_by_its_timing_is_booked_under_it(self) -> None:
        """Ground-truth rule 5: a run only on labelled pull requests or after merge loses its points to that cause."""
        for cause in ("labelled-pr", "after-merge"):
            with self.subTest(cause=cause):
                warned = replace(place(WARN, "pytest"), result=Result(status=WARN, message="", causes=(cause,)))
                [lost] = losses(score([report("tests-run", WARN, warned)]))
                self.assertEqual(lost.cause, cause)

    def test_each_warning_is_booked_under_what_it_lacks(self) -> None:
        """Ground-truth rule 1: core-only warning flags and line coverage are separate causes, not "not enforced"."""
        files = {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nadd_compile_options(-Wall)\n"
            "add_executable(p main.cpp)\nenable_testing()\nadd_test(NAME p COMMAND p)\n",
            "main.cpp": "int main() { return 0; }\n",
            "x/__init__.py": "def f():\n    return 1\n",
            "tests/test_x.py": "from x import f\n\n\ndef test_x():\n    assert f() == 1\n",
            **github_job(
                "ubuntu-latest",
                "cmake -B b",
                "cmake --build b",
                "ctest --test-dir b",
                "pytest --cov=x --cov-fail-under=90",
            ),
        }
        with temp_project(files) as root:
            scored = analyse(make_context(root), discover().checks).score
        if scored is None:
            self.fail("no score")
        causes = {(lost.check, lost.ecosystem): each.cause for each in scored.losses() for lost in each.slots}
        self.assertEqual(causes[("compiler-warnings", "C++")], "core-only")
        self.assertEqual(causes[("coverage", "Python")], "line-coverage")
        self.assertNotIn("warning", causes.values())

    def test_an_error_held_by_unproven_ci_is_booked_under_it(self) -> None:
        """Ground-truth rule 16: ci-current's error on a CI with no proof it runs is its own cause, not "unknown"."""
        erred = replace(place(UNKNOWN), result=Result(status=UNKNOWN, message="", causes=("unproven",)))
        [lost] = losses(score([report("ci-current", UNKNOWN, erred)]))
        self.assertEqual(lost.cause, "unproven")

    def test_the_json_lists_the_losses(self) -> None:
        data = json.loads(json.dumps(score([report("static-analysis", FAIL, place(FAIL))]).as_dict()))
        [lost] = data["losses"]
        self.assertEqual((lost["cause"], lost["points"]), ("absent", 100.0))
        self.assertEqual(lost["slots"][0]["check"], "static-analysis")


if __name__ == "__main__":
    unittest.main()


class LossViewTests(unittest.TestCase):
    """Every view says where the points are lost, before what would add them."""

    analysis: ClassVar[Analysis]

    @classmethod
    def setUpClass(cls) -> None:
        from tests.test_views import _analysis

        cls.analysis = _analysis()

    def test_the_text_report_lists_each_cause_with_its_heaviest_slots(self) -> None:
        from project_validator.views import text

        report = text.render(self.analysis, scored=True)
        self.assertIn("Where points are lost:", report)
        self.assertLess(report.index("Where points are lost:"), report.index("Next steps:"))
        self.assertRegex(report, r"\n  - Gates that fail: [\d.]+ points in \d+ slots?; put the gate in place")
        self.assertRegex(report, r"\n      - [\w-]+( \([^)]*\))?: [\d.]+ points")

    def test_the_tui_has_a_page_for_it(self) -> None:
        from project_validator.views import tui

        self.assertIn("Gates that fail", tui.losses_page(self.analysis))

    def test_the_html_report_has_a_section_for_it(self) -> None:
        from project_validator.views import html

        page = html.render(self.analysis)
        self.assertIn('id="lost"', page)
        self.assertIn("Gates that fail", page)
        self.assertLess(page.index('id="lost"'), page.index('id="next"'))

    @requires_rich
    def test_the_console_report_lists_it(self) -> None:
        import io

        from project_validator.views import console

        stream = io.StringIO()
        console.render(self.analysis, stream, width=200)
        output = stream.getvalue()
        self.assertIn("Where points are lost", output)
        self.assertLess(output.index("Where points are lost"), output.index("Next steps"))


class LossCodeTests(unittest.TestCase):
    """Commands in `code` marks show as code in HTML and plain in text views, never as raw marks (upstream #549)."""

    analysis: ClassVar[Analysis]

    @classmethod
    def setUpClass(cls) -> None:
        from tests.test_views import _analysis

        weaker = replace(place(WARN, "cmake-format"), result=Result(status=WARN, message="", causes=("fix-mode",)))
        cls.analysis = replace(_analysis(), score=score([report("code-formatting", WARN, weaker)]))

    def test_the_html_report_shows_them_as_code(self) -> None:
        from project_validator.views import html

        page = html.render(self.analysis)
        self.assertIn("(<code>git diff --exit-code</code>)", page)
        self.assertNotIn("`git diff --exit-code`", page)

    def test_the_text_views_show_them_plain(self) -> None:
        from project_validator.views import text, tui

        scored = self.analysis.score or self.fail("not scored")
        for shown in (text.score_lines(scored), [tui.losses_page(self.analysis)]):
            with self.subTest(shown=shown[0]):
                self.assertIn("(git diff --exit-code)", "\n".join(shown))
                self.assertNotIn("`", "\n".join(shown))

    @requires_rich
    def test_the_console_shows_them_plain(self) -> None:
        import io

        from project_validator.views import console

        stream = io.StringIO()
        console.render(self.analysis, stream, width=300)
        self.assertIn("(git diff --exit-code)", stream.getvalue())
        self.assertNotIn("`git diff --exit-code`", stream.getvalue())

    def test_a_project_page_shows_them_as_code(self) -> None:
        from project_reports import site

        scored = self.analysis.score or self.fail("not scored")
        card = site.losses_card(scored.as_dict())
        self.assertIn("(<code>git diff --exit-code</code>)", card)


class ProjectReportLossTests(unittest.TestCase):
    """Project report pages and their preview comment show losses; a night recorded before losses existed renders."""

    SCORED: ClassVar[dict[str, object]] = score([report("static-analysis", FAIL, place(FAIL))]).as_dict()

    def test_a_project_page_lists_the_losses(self) -> None:
        from project_reports import site

        self.assertIn("Gates that fail", site.losses_card(self.SCORED))
        self.assertIn('<ul class="slots"><li><code>static-analysis</code>', site.losses_card(self.SCORED))
        self.assertEqual(site.losses_card({"percent": 100}), "")

    def test_the_preview_says_where_points_are_lost(self) -> None:
        from project_reports.__main__ import loss_lines

        self.assertEqual(
            loss_lines(self.SCORED),
            ["Where points are lost:", "", "- Gates that fail: 100 points (`static-analysis` (C++))", ""],
        )
        self.assertEqual(loss_lines({"percent": 100}), [])
