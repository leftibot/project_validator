"""A score against an earlier one (upstream #295): losses first, slot by slot, then gains; `--no-regression`."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from project_validator.cli import EXIT_FAILURE, EXIT_SUCCESS, EXIT_USAGE, main
from project_validator.comparison import Change, ComparisonError, compare, earlier
from project_validator.core import Placed, Result, Status
from project_validator.runner import Report
from project_validator.score import SCORE_VERSION, score
from tests.support import FIXTURES
from tests.test_score import place, project_wide, report

PASS, WARN, FAIL, UNKNOWN = Status.PASS, Status.WARN, Status.FAIL, Status.UNKNOWN


def _before(*reports: Report) -> dict[str, object]:
    """The score of `reports`, as an earlier run's JSON holds it."""
    data: dict[str, object] = json.loads(json.dumps(score(list(reports)).as_dict()))
    return data


class CompareTests(unittest.TestCase):
    def test_a_change_of_auxiliary_code_names_its_place(self) -> None:
        """#934: apart from its unit's product code."""
        change = Change(
            check="lint", ecosystem="C++", unit=".", tier="auxiliary", before=None, after=Status.FAIL, points=-1.234567
        )
        self.assertEqual(
            change.as_dict(),
            {
                "check": "lint",
                "ecosystem": "C++",
                "unit": ".",
                "place": "check-lint--cpp--root--auxiliary",
                "tier": "auxiliary",
                "before": None,
                "after": "FAIL",
                "points": -1.2346,
                "tools_lost": [],
                "tools_gained": [],
            },
        )
        self.assertEqual(replace(change, before=Status.PASS).as_dict()["before"], "PASS")

    def test_nothing_changed_is_no_regression(self) -> None:
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy")), project_wide("license", PASS)]
        compared = compare(_before(*reports), score(reports))
        self.assertEqual((compared.regressions, compared.gains, compared.percent_delta), ((), (), 0.0))

    def test_a_gate_that_stops_passing_is_a_regression_with_its_points(self) -> None:
        before = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")), project_wide("license", PASS))
        after = score([report("static-analysis", FAIL, place(FAIL)), project_wide("license", PASS)])
        compared = compare(before, after)
        [lost] = compared.regressions
        self.assertEqual((lost.check, lost.before, lost.after), ("static-analysis", PASS, FAIL))
        self.assertAlmostEqual(lost.points, -100 * 2 / 2.5)  # its 2 slots of the 2.5 (see `PRIORITY`)
        self.assertEqual(lost.tools_lost, ("clang-tidy",))
        self.assertEqual(compared.percent_delta, -80.0)
        self.assertEqual(lost.describe(), "static-analysis (C++): pass → fail, -80 points; no longer runs clang-tidy")

    def test_a_loss_of_under_a_point_is_a_regression(self) -> None:
        others = [project_wide(f"check-{at}", PASS) for at in range(150)]
        before = _before(report("sanitizers", PASS, place(PASS, "ASan")), *others)
        [lost] = compare(before, score([report("sanitizers", WARN, place(WARN, "ASan")), *others])).regressions
        self.assertAlmostEqual(lost.points, -50 / 101)

    def test_a_tool_gained_without_points_is_no_regression(self) -> None:
        before = _before(report("sanitizers", PASS, place(PASS, "ASan")))
        compared = compare(before, score([report("sanitizers", PASS, place(PASS, "ASan", "TSan"))]))
        self.assertEqual((compared.regressions, [gain.tools_gained for gain in compared.gains]), ((), [("TSan",)]))

    def test_a_tool_the_slot_stops_running_is_a_regression_even_when_another_fills_it(self) -> None:
        before = _before(report("sanitizers", PASS, place(PASS, "ASan", "UBSan")))
        [lost] = compare(before, score([report("sanitizers", PASS, place(PASS, "ASan"))])).regressions
        self.assertEqual(lost.tools_lost, ("UBSan",))

    def test_an_answer_no_longer_known_is_a_regression(self) -> None:
        before = _before(report("coverage", FAIL, place(FAIL)))
        [lost] = compare(before, score([report("coverage", UNKNOWN, place(UNKNOWN))])).regressions
        self.assertEqual((lost.before, lost.after, lost.points), (FAIL, UNKNOWN, 0.0))

    def test_a_new_slot_not_filled_is_a_regression(self) -> None:
        """New code with no gate lowers the score: tool it, or don't add it."""
        before = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")))
        after = score(
            [report("static-analysis", PASS, place(PASS, "clang-tidy"), place(FAIL, ecosystem="Python"))],
            sizes={("C++", "."): 0.5, ("Python", "."): 0.5},
        )
        [lost] = compare(before, after).regressions
        self.assertEqual((lost.ecosystem, lost.before, lost.after), ("Python", None, FAIL))
        self.assertIn("new → fail", lost.describe())

    def test_a_new_slot_filled_is_no_change(self) -> None:
        """New code that comes with its gate loses nothing."""
        before = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")))
        after = score(
            [report("static-analysis", PASS, place(PASS, "clang-tidy"), place(PASS, "ruff", ecosystem="Python"))],
            sizes={("C++", "."): 0.5, ("Python", "."): 0.5},
        )
        compared = compare(before, after)
        self.assertEqual((compared.regressions, compared.gains), ((), ()))

    def test_a_cell_of_the_earlier_score_that_is_not_one_is_left_out(self) -> None:
        before = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")))
        before["cells"] = ["not a cell", *before["cells"]]  # type: ignore[misc]
        [lost] = compare(before, score([report("static-analysis", FAIL, place(FAIL))])).regressions
        self.assertEqual(lost.before, PASS)  # the cell after the bad one is still read

    def test_earlier_cells_that_are_not_a_list_are_none(self) -> None:
        before = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")))
        before["cells"] = 5
        [lost] = compare(before, score([report("static-analysis", FAIL, place(FAIL))])).regressions
        self.assertIsNone(lost.before)

    def test_an_earlier_cell_without_status_weight_or_tool_list_is_unknown_unfilled_and_untooled(self) -> None:
        before = _before(report("coverage", PASS, place(PASS, "gcovr")))
        cells = before["cells"]
        assert isinstance(cells, list)  # noqa: S101 - a score's cells are a list
        cell: dict[str, object] = cells[0]
        del cell["status"], cell["weight"]
        cell["tools"] = "gcovr"
        [gained] = compare(before, score([report("coverage", PASS, place(PASS, "gcovr"))])).gains
        self.assertEqual((gained.before, gained.points, gained.tools_gained), (UNKNOWN, 100.0, ("gcovr",)))

    def test_an_earlier_cell_without_a_place_is_the_project_s(self) -> None:
        """Matched, the slot that still fails is no change; a new slot unfilled would be a loss."""
        before = _before(project_wide("license", FAIL))
        cells = before["cells"]
        assert isinstance(cells, list)  # noqa: S101 - a score's cells are a list
        for name in ("ecosystem", "unit"):
            del cells[0][name]
        compared = compare(before, score([project_wide("license", FAIL)]))
        self.assertEqual((compared.regressions, compared.gains), ((), ()))

    def test_a_slot_that_fills_more_is_a_gain(self) -> None:
        before = _before(report("static-analysis", WARN, place(WARN, "clang-tidy")))
        compared = compare(before, score([report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))]))
        [gained] = compared.gains
        self.assertEqual((gained.points, gained.tools_gained), (50.0, ("cppcheck",)))
        self.assertEqual(compared.regressions, ())

    def test_less_reach_is_a_regression(self) -> None:
        partial = Placed(ecosystem="C++", unit=".", result=Result(status=PASS, message="", share=0.5), tools=("gcovr",))
        before = _before(report("coverage", PASS, place(PASS, "gcovr")))
        [lost] = compare(before, score([report("coverage", PASS, partial)])).regressions
        self.assertEqual((lost.before, lost.after, lost.points), (PASS, PASS, -50.0))

    def test_a_loss_under_a_point_is_a_regression(self) -> None:
        nearly = Placed(
            ecosystem="C++", unit=".", result=Result(status=PASS, message="", share=0.995), tools=("gcovr",)
        )
        before = _before(report("coverage", PASS, place(PASS, "gcovr")))
        [lost] = compare(before, score([report("coverage", PASS, nearly)])).regressions
        self.assertAlmostEqual(lost.points, -0.5)

    def test_an_answer_that_becomes_known_at_no_points_is_no_regression(self) -> None:
        before = _before(report("coverage", UNKNOWN, place(UNKNOWN)))
        compared = compare(before, score([report("coverage", FAIL, place(FAIL))]))
        self.assertEqual(compared.regressions, ())

    def test_the_percent_delta(self) -> None:
        before = _before(report("static-analysis", FAIL, place(FAIL)))
        compared = compare(before, score([report("static-analysis", PASS, place(PASS, "clang-tidy"))]))
        self.assertEqual((compared.before_percent, compared.percent_delta), (0.0, 100.0))

    def test_another_score_version_is_not_compared(self) -> None:
        before = {**_before(report("license", PASS, place(PASS, ecosystem=""))), "version": "6"}
        with self.assertRaisesRegex(ComparisonError, f"score version 6, not {SCORE_VERSION}"):
            compare(before, score([report("license", PASS, place(PASS, ecosystem=""))]))


class OutputTests(unittest.TestCase):
    BEFORE = _before(report("static-analysis", PASS, place(PASS, "clang-tidy")), project_wide("license", FAIL))
    AFTER = score([report("static-analysis", FAIL, place(FAIL)), project_wide("license", PASS)])

    def test_the_lines_lead_with_the_regressions(self) -> None:
        lines = compare(self.BEFORE, self.AFTER).lines("before.json")
        self.assertEqual(
            lines,
            [
                "Since before.json: 80% → 20% (-60 points)",
                "Regressions:",
                "  - static-analysis (C++): pass → fail, -80 points; no longer runs clang-tidy",
                "Gains:",
                "  - license: fail → pass, +20 points",
            ],
        )

    def test_markdown_lines(self) -> None:
        lines = compare(self.BEFORE, self.AFTER).lines("before.json", markdown=True)
        self.assertEqual(
            lines[0],
            "**Since `before.json`:** 80% → 20% (-60 points)",
        )
        self.assertIn("- static-analysis (C++): pass → fail, -80 points; no longer runs clang-tidy", lines)

    def test_the_json(self) -> None:
        data = json.loads(json.dumps(compare(self.BEFORE, self.AFTER).as_dict()))
        self.assertEqual((data["before"], data["percent_delta"]), ({"percent": 80.0}, -60.0))
        self.assertNotIn("level_delta", data)
        [lost] = data["regressions"]
        self.assertEqual(
            {key: lost[key] for key in ("check", "before", "after", "points", "tools_lost")},
            {
                "check": "static-analysis",
                "before": "PASS",
                "after": "FAIL",
                "points": -80.0,
                "tools_lost": ["clang-tidy"],
            },
        )
        self.assertEqual(data["gains"][0]["check"], "license")


class EarlierTests(unittest.TestCase):
    def test_reads_the_score_of_an_earlier_runs_json_or_a_score_alone(self) -> None:
        scored = _before(project_wide("license", PASS))
        with tempfile.TemporaryDirectory() as folder:
            for name, document in (("run.json", {"format": "results", "score": scored}), ("score.json", scored)):
                path = Path(folder) / name
                path.write_text(json.dumps(document), encoding="utf-8")
                self.assertEqual(earlier(path), scored)

    def test_a_file_without_a_score_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for text in ('{"format": "results", "results": []}', "not json", "[1]"):
                path = Path(folder) / "before.json"
                path.write_text(text, encoding="utf-8")
                with self.subTest(text=text), self.assertRaisesRegex(ComparisonError, "before.json"):
                    earlier(path)


class CompareCliTests(unittest.TestCase):
    """`--compare BEFORE.json` and `--no-regression`."""

    BARE, CONFIGURED = str(FIXTURES / "bare_python"), str(FIXTURES / "well_configured_python")

    def _run(self, *arguments: str) -> tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["--only", "static-analysis", *arguments])
        return code, output.getvalue(), errors.getvalue()

    def _earlier(self, folder: str, project: str) -> str:
        path = Path(folder) / "before.json"
        path.write_text(self._run("--format", "json", "--score", project)[1], encoding="utf-8")
        return str(path)

    def test_the_json_and_text_say_what_changed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            before = self._earlier(folder, self.BARE)
            code, output, _ = self._run("--format", "json", "--score", "--compare", before, self.CONFIGURED)
            text = self._run("--compare", before, "--color", "never", self.CONFIGURED)[1]
            markdown = self._run("--compare", before, "--format", "markdown", self.CONFIGURED)[1]
        compared = json.loads(output)["compared"]
        self.assertEqual((code, compared["regressions"]), (EXIT_SUCCESS, []))
        self.assertEqual(compared["gains"][0]["check"], "static-analysis")
        self.assertIn(f"Since {before}: 0% → 100% (+100 points)", text)
        self.assertIn(f"**Since `{before}`:** 0% → 100%", markdown)

    def test_no_regression_fails_a_run_that_loses_points(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            before = self._earlier(folder, self.CONFIGURED)
            self.assertNotIn("regressed", self._run("--compare", before, self.BARE)[2])
            code, _, errors = self._run("--compare", before, "--no-regression", self.BARE)
            self.assertEqual(self._run("--compare", before, "--no-regression", self.CONFIGURED)[0], EXIT_SUCCESS)
        self.assertEqual(code, EXIT_FAILURE)  # the bare project fails its check as well: what fails it is said
        self.assertIn("project_validator: regressed since the earlier score: static-analysis (Python): pass → ", errors)

    def test_no_regression_alone_fails_a_passing_run_that_stops_running_a_tool(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(self._earlier(folder, self.CONFIGURED))
            document = json.loads(path.read_text(encoding="utf-8"))
            document["score"]["cells"][0]["tools"].append("pylint")
            path.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(self._run("--compare", str(path), self.CONFIGURED)[0], EXIT_SUCCESS)
            code, _, errors = self._run("--compare", str(path), "--no-regression", self.CONFIGURED)
        self.assertEqual(code, EXIT_FAILURE)
        self.assertIn("no longer runs pylint", errors)

    def test_what_cannot_be_compared_is_a_usage_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            missing = str(Path(folder) / "missing.json")
            before = self._earlier(folder, self.BARE)
            for arguments, said in (
                (("--compare", missing), "missing.json cannot be read as JSON"),
                (("--no-regression",), "--no-regression needs --compare"),
                (("--facts", "--compare", before), "--compare and --no-regression need the analysis, not --facts"),
            ):
                with self.subTest(arguments=arguments):
                    code, _, errors = self._run(*arguments, self.BARE)
                    self.assertEqual(code, EXIT_USAGE)
                    self.assertIn(said, errors)


if __name__ == "__main__":
    unittest.main()
