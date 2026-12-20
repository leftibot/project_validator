"""Missed code fails whatever the rung of the reached code (ground-truth rules, section 4)."""

from __future__ import annotations

import unittest
from dataclasses import dataclass

from project_validator.core import Detail, Result, Status
from project_validator.judging import _reached
from project_validator.policy import UNREAD
from project_validator.questions.reach import Reach


class _OfUnit:
    """What makes a stand-in a unit's answer."""

    language = "Python"
    unit = "."

    def as_dict(self) -> dict[str, object]:
        return {}


@dataclass(frozen=True)
class _Answer(_OfUnit):
    reach: Reach


_MISSED = _Answer(Reach(share=0.75, lines=100, missed=(("tools", 25),)))


@dataclass(frozen=True)
class _LateAnswer(_OfUnit):
    """With what the runs after merge add (`ToolAnswer.late_reach`); None: they reach the rest."""

    reach: Reach | None
    late_reach: Reach | None


@dataclass(frozen=True)
class _UnreadLateAnswer(_LateAnswer):
    """With a job not read, which may gate the code only runs after merge reach (`ToolAnswer.unknowns`)."""

    unknowns: tuple[str, ...] = ("the job x: computed (ci.yml)",)


class ReachAnyRungTests(unittest.TestCase):
    def test_a_warning_that_misses_code_fails(self) -> None:
        result = _reached(Result.warned("runs after merge only", cause="core-only"), _MISSED, allow_unknown=False)
        self.assertEqual(result.status, Status.FAIL)

    def test_a_failing_warning_keeps_only_a_warning_s_credit_for_what_it_reaches(self) -> None:
        """Otherwise missing code would score above covering all of it after merge (0.75 > 0.5)."""
        result = _reached(Result.warned("runs after merge only", cause="core-only"), _MISSED, allow_unknown=False)
        self.assertAlmostEqual(result.fill, 0.375)
        self.assertIs(result.status, Status.FAIL)

    def test_a_pass_that_misses_code_keeps_its_reached_share(self) -> None:
        result = _reached(Result.passed("ruff runs"), _MISSED, allow_unknown=False)
        self.assertEqual((result.status, result.fill), (Status.FAIL, 0.75))


# Half the code is gated before merge; runs after merge reach a quarter more; no run reaches the last quarter.
_HALF_LATE = _LateAnswer(
    reach=Reach(share=0.5, lines=100, missed=(("late", 25), ("tools", 25))),
    late_reach=Reach(share=0.75, lines=100, missed=(("tools", 25),)),
)


class LinesByToolTests(unittest.TestCase):
    """Each file's lines take the causes of the strongest tool reaching it (#937)."""

    def test_missed_code_is_absent_beside_the_reached_code_s_own_causes(self) -> None:
        warned = _reached(Result.warned("runs", cause="core-only"), _MISSED, allow_unknown=False)
        self.assertEqual(warned.histogram, ((("core-only",), 0.75), (("absent",), 0.25)))
        passed = _reached(Result.passed("ruff runs"), _MISSED, allow_unknown=False)
        self.assertEqual(passed.histogram, (((), 0.75), (("absent",), 0.25)))

    def test_code_only_runs_after_merge_reach_is_held_by_it_and_its_own_causes(self) -> None:
        passed = _reached(Result.passed("ruff runs"), _HALF_LATE, allow_unknown=False)
        self.assertEqual((passed.status, passed.causes), (Status.FAIL, ()))
        self.assertEqual(passed.histogram, (((), 0.5), (("after-merge",), 0.25), (("absent",), 0.25)))
        warned = _reached(Result.warned("runs", cause="core-only"), _HALF_LATE, allow_unknown=False)
        self.assertEqual(
            warned.histogram,
            ((("core-only",), 0.5), (("after-merge", "core-only"), 0.25), (("absent",), 0.25)),
        )

    def test_code_all_runs_reach_only_some_after_merge_warns_with_both_parts(self) -> None:
        answer = _LateAnswer(reach=Reach(share=0.5, lines=100, missed=(("late", 25), ("old", 25))), late_reach=None)
        passed = _reached(Result.passed("ruff runs"), answer, allow_unknown=False)
        self.assertEqual((passed.status, passed.causes), (Status.WARN, ("after-merge",)))
        self.assertEqual(passed.message, "ruff runs, but only after merge on late, old")
        self.assertEqual(passed.histogram, (((), 0.5), (("after-merge",), 0.5)))
        warned = _reached(Result.warned("runs", cause="core-only"), answer, allow_unknown=False)
        self.assertEqual(warned.histogram, ((("core-only",), 0.5), (("after-merge", "core-only"), 0.5)))


# Runs whose files are not known may reach generated/, for a reason given at its place.
_UNREAD = Reach(
    share=0.75,
    lines=100,
    missed=(("tools", 25),),
    unread=(("generated", 5),),
    reasons=(Detail("$FILES is not known", file="ci.yml", line=3),),
)


class UnreadReachTests(unittest.TestCase):
    def test_reach_not_known_is_unknown_and_says_what_only_runs_after_merge_reach(self) -> None:
        answer = _LateAnswer(reach=_UNREAD, late_reach=None)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(result.message.startswith("what its runs reach of the Python code is unknown"))
        self.assertIn("only runs after merge reach tools (25 lines, 25% of the Python lines)", result.details)

    def test_code_no_run_reaches_fails_beside_it_saying_why_at_its_place(self) -> None:
        """docs/rules.md section 1, rule 1."""
        result = _reached(Result.passed("ruff check runs"), _Answer(_UNREAD), allow_unknown=False)
        self.assertEqual(result.status, Status.FAIL)
        [why] = (found for found in result.details if "$FILES" in found)
        self.assertEqual((why, getattr(why, "file", None)), (f"{UNREAD}$FILES is not known", "ci.yml"))


class StrongestToolTests(unittest.TestCase):
    """The strongest tool wins, per file: code only runs after merge reach warns, code nothing reaches fails."""

    def test_code_only_runs_after_merge_reach_warns(self) -> None:
        answer = _LateAnswer(reach=_MISSED.reach, late_reach=None)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.message, "ruff check runs, but only after merge on tools")

    def test_each_place_reached_only_after_merge_is_named(self) -> None:
        answer = _LateAnswer(reach=Reach(share=0.7, lines=100, missed=(("tools", 25), ("docs", 5))), late_reach=None)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(result.message, "ruff check runs, but only after merge on tools, docs")

    def test_code_only_runs_after_merge_reach_beside_a_job_not_read_is_unknown(self) -> None:
        """The job may gate it before merge (docs/rules.md section 1, rule 2)."""
        answer = _UnreadLateAnswer(reach=_MISSED.reach, late_reach=None)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(result.message.startswith("whether a run before merge reaches the Python code is unknown"))
        # What is known fills: the 75% gated before merge whole, the 25% only after merge as a warning (#930).
        self.assertEqual(result.floor, 0.75 + 0.5 * 0.25)
        self.assertEqual(_reached(Result.passed("ruff check runs"), answer, allow_unknown=True).status, Status.WARN)
        # A pass that reaches everything before merge has nothing to lift.
        whole = _UnreadLateAnswer(reach=Reach(share=1.0, lines=100, missed=()), late_reach=None)
        self.assertEqual(
            _reached(Result.warned("ruff check runs late", cause="core-only"), whole, allow_unknown=False).status,
            Status.WARN,
        )
        self.assertIn("only runs after merge reach tools (25 lines, 25% of the Python lines)", result.details)

    def test_code_no_run_reaches_still_fails_with_credit_for_each_rung(self) -> None:
        late = Reach(share=0.9, lines=100, missed=(("bench", 10),))
        answer = _LateAnswer(reach=Reach(share=0.75, lines=100, missed=(("tools", 15), ("bench", 10))), late_reach=late)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(result.status, Status.FAIL)
        self.assertAlmostEqual(result.fill, 0.75 + 0.5 * 0.15)
        self.assertIn("no run reaches bench (10 lines, 10% of the Python lines)", result.details)

    def test_code_no_run_reaches_fails_beside_a_job_not_read(self) -> None:
        """Rule 1 comes before rule 2 (docs/rules.md section 1): a gate's miss is a defect the repository holds."""
        late = Reach(share=0.9, lines=100, missed=(("bench", 10),))
        answer = _UnreadLateAnswer(reach=Reach(share=0.75, lines=100, missed=(("bench", 25),)), late_reach=late)
        self.assertEqual(_reached(Result.passed("ruff check runs"), answer, allow_unknown=False).status, Status.FAIL)

    def test_a_place_only_runs_after_merge_reach_is_counted_without_what_no_run_reaches_in_it(self) -> None:
        """A place is named by what its runs miss, so the runs after merge may leave a part of one (upstream #750)."""
        gated = (("app.py", 5), ("lib/", 30), ("tools/a.py", 4), ("tools/a.pyx", 6))
        late = Reach(share=0.79, lines=100, missed=(("lib/made/", 10), ("lib/old.py", 5), ("tools/a.pyx", 6)))
        answer = _LateAnswer(reach=Reach(share=0.55, lines=100, missed=gated), late_reach=late)
        result = _reached(Result.passed("ruff check runs"), answer, allow_unknown=False)
        self.assertEqual(
            result.details,
            (
                "no run reaches lib/made/ (10 lines, 10% of the Python lines)",
                "no run reaches lib/old.py (5 lines, 5% of the Python lines)",
                "no run reaches tools/a.pyx (6 lines, 6% of the Python lines)",
                "only runs after merge reach app.py (5 lines, 5% of the Python lines)",
                "only runs after merge reach lib/ (15 lines, 15% of the Python lines)",
                "only runs after merge reach tools/a.py (4 lines, 4% of the Python lines)",
                "make its runs reach lib/made/, lib/old.py, tools/a.pyx too",
            ),
        )

    def test_a_warning_whose_code_runs_only_after_merge_in_part_keeps_its_own_cause(self) -> None:
        """Its after-merge lines are short of the bar twice: late, and its own cause (#931)."""
        answer = _LateAnswer(reach=_MISSED.reach, late_reach=None)
        warned = Result.warned("coverage is enforced, but not branch coverage", cause="line-coverage")
        result = _reached(warned, answer, allow_unknown=False)
        self.assertEqual((result.status, result.causes), (Status.WARN, ("after-merge", "line-coverage")))

    def test_runs_only_after_merge_on_all_the_code_warn(self) -> None:
        answer = _LateAnswer(reach=Reach(share=0.0, lines=100, missed=(("src", 100),)), late_reach=None)
        warned = Result.warned("ruff check runs only after merge", cause="after-merge")
        self.assertEqual(_reached(warned, answer, allow_unknown=False).status, Status.WARN)


if __name__ == "__main__":
    unittest.main()
