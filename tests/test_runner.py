from __future__ import annotations

import itertools
import unittest
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import NoReturn, cast
from unittest.mock import patch

from project_validator.core import (
    Check,
    CheckFunction,
    Context,
    ExtractionError,
    Placed,
    Progress,
    Result,
    Status,
)
from project_validator.facts import Fact, Facts, Origin, Unknown
from project_validator.plugins import discover
from project_validator.runner import Report, SelectionError, product_only, run_checks, select, succeeded
from tests.support import PROJECT_LAYOUTS, layout_project, make_context, temp_project


def _check(name: str, run: CheckFunction) -> Check:
    return Check(name=name, description=name, run=run)


PASSING = _check("passing", lambda context: Result.passed("ok"))
WARNING = _check("warning", lambda context: Result.warned("hmm", cause="core-only"))


class SelectTests(unittest.TestCase):
    def test_only_and_skip(self) -> None:
        self.assertEqual(select([PASSING, WARNING], only=["warning"]), [WARNING])
        self.assertEqual(select([PASSING, WARNING], skip=["warning"]), [PASSING])

    def test_an_unknown_name_is_rejected(self) -> None:
        with self.assertRaises(SelectionError) as raised:
            select([PASSING], only=["nope"])
        self.assertEqual(str(raised.exception), "unknown check: nope")

    def test_several_unknown_names_are_rejected_together(self) -> None:
        with self.assertRaises(SelectionError) as raised:
            select([PASSING], only=["nope"], skip=["never"])
        self.assertEqual(str(raised.exception), "unknown checks: never, nope")

    def test_former_names_select_a_check(self) -> None:
        renamed = Check(name="new-name", description="", run=PASSING.run, aliases=("old-name",))
        self.assertEqual(select([PASSING, renamed], only=["old-name"]), [renamed])
        self.assertEqual(select([PASSING, renamed], skip=["old-name"]), [PASSING])


class RunChecksTests(unittest.TestCase):
    def test_misbehaving_checks_are_errors_and_do_not_stop_the_others(self) -> None:
        def explode(context: Context) -> NoReturn:
            raise ValueError("boom")

        def wrong_type(context: Context) -> Result:
            return cast(Result, "ok")

        checks = [_check("raises", explode), _check("wrong-type", wrong_type), PASSING]
        for layout in PROJECT_LAYOUTS:
            with layout_project(self, layout) as root:
                reports = run_checks(checks, make_context(root))
                self.assertEqual([r.result.status for r in reports], [Status.UNKNOWN, Status.UNKNOWN, Status.PASS])
                self.assertEqual(reports[0].result.message, "check raised ValueError: boom")
                self.assertEqual(reports[1].result.message, "check returned str instead of a Result")

    def test_each_check_is_announced_as_it_starts_and_ends_with_its_time(self) -> None:
        events: list[Progress] = []
        with temp_project({"README.md": "x\n"}) as root:
            context = make_context(root)
            context.observe(events.append)
            # A clock a second on at each reading: a check's time is the readings while it runs.
            with patch("time.perf_counter", side_effect=itertools.count(1000.0)):
                run_checks([PASSING, WARNING], context)
        events = [event for event in events if event.kind == "check"]
        timed = [replace(event, seconds=0.0) for event in events]
        self.assertEqual(
            timed,
            [
                Progress(kind="check", name="passing", done=False, index=1, total=2),
                Progress(kind="check", name="passing", done=True, index=1, total=2),
                Progress(kind="check", name="warning", done=False, index=2, total=2),
                Progress(kind="check", name="warning", done=True, index=2, total=2),
            ],
        )
        self.assertTrue(all(0 < event.seconds < 100 for event in events if event.done), events)


class KnownFloorTests(unittest.TestCase):
    """An unknown result carries what the known facts alone earn, by re-running the check without them (#478)."""

    def _hiding(self, context: Context) -> Result:
        hidden = any(isinstance(fact, Unknown) and fact.hides == "commands" for fact in context.facts)
        return (
            Result(status=Status.UNKNOWN, message="not known")
            if hidden
            else Result.warned("advisory", cause="core-only")
        )

    def test_an_unknown_result_s_floor_is_its_known_fill(self) -> None:
        with temp_project({"README.md": "x\n"}) as root:
            [report] = run_checks([_check("hidden", self._hiding)], self._unknown_context(root))
        self.assertEqual((report.result.status, report.result.floor), (Status.UNKNOWN, 0.5))

    def test_a_known_result_is_not_run_again(self) -> None:
        with temp_project({"README.md": "x\n"}) as root:
            [report] = run_checks([_check("known", self._hiding)], make_context(root))
        self.assertEqual((report.result.status, report.result.floor), (Status.WARN, 0.0))

    def _unknown_context(self, root: Path) -> Context:
        context = make_context(root)
        context._extracted = Facts((*context.facts, Unknown(origin=Origin(path="ci.yml"), subject="s", reason="r")))
        return context

    def test_each_unknown_place_s_floor_is_its_own_known_fill(self) -> None:
        def placed(unit: str, status: Status) -> Placed:
            causes = ("core-only",) if status is Status.WARN else ()
            return Placed(ecosystem="C++", unit=unit, result=Result(status=status, message=unit, causes=causes))

        def places(context: Context) -> Result:
            hidden = any(isinstance(fact, Unknown) for fact in context.facts)
            found = (placed("a", Status.UNKNOWN), placed("b", Status.PASS), placed("c", Status.UNKNOWN))
            known = (placed("a", Status.WARN), placed("b", Status.PASS))
            return Result(status=Status.WARN, message="mixed", places=found if hidden else known, causes=("core-only",))

        with temp_project({"README.md": "x\n"}) as root:
            [report] = run_checks([_check("places", places)], self._unknown_context(root))
        floors = [(place.unit, place.result.status, place.result.floor) for place in report.result.places]
        self.assertEqual(floors, [("a", Status.UNKNOWN, 0.5), ("b", Status.PASS, 0.0), ("c", Status.UNKNOWN, 0.0)])
        self.assertEqual(report.result.floor, 0.0)  # the check as a whole is not unknown

    def test_a_result_with_no_unknown_place_is_run_once(self) -> None:
        calls: list[Context] = []

        def known(context: Context) -> Result:
            calls.append(context)
            place = Placed(ecosystem="C++", unit=".", result=Result.passed("ok"))
            return Result(status=Status.PASS, message="ok", places=(place,))

        with temp_project({"README.md": "x\n"}) as root:
            run_checks([_check("known", known)], self._unknown_context(root))
        self.assertEqual(len(calls), 1)


class ExtractionFailureTests(unittest.TestCase):
    def test_a_failing_extractor_is_tried_once_and_judges_nothing_that_needs_the_facts(self) -> None:
        calls: list[object] = []

        def failing(project: object) -> Iterator[Fact]:
            calls.append(project)
            raise RuntimeError("boom")

        files = {"CMakeLists.txt": "project(x CXX)\n", "src/a.cpp": "", "LICENSE": "MIT License\n"}
        with temp_project(files) as root, patch("project_validator.facts.structure.structure_facts", failing):
            context = make_context(root)
            reports = run_checks(discover().checks, context)
        self.assertEqual(len(calls), 1)
        errors = {r.result.message for r in reports if r.result.status is Status.UNKNOWN}
        cause = "the facts could not be extracted: the project's structure raised RuntimeError: boom"
        self.assertEqual(errors, {f"not judged: {cause}"})
        self.assertEqual(str(context.extraction_error), cause)
        judged = {r.check.name for r in reports if r.result.status is not Status.UNKNOWN}
        self.assertIn("ci-present", judged)  # reads no facts
        self.assertGreater(len(reports) - len(judged), 20)

    def test_whatever_else_extraction_raises_is_kept_as_the_one_error(self) -> None:
        with (
            temp_project({"CMakeLists.txt": ""}) as root,
            patch("project_validator.extraction.extract_facts", side_effect=RuntimeError("boom")),
        ):
            context = make_context(root)
            with self.assertRaises(ExtractionError):
                context.facts  # noqa: B018 - the property is what raises
            with self.assertRaises(ExtractionError):
                context.facts  # noqa: B018 - and raises again, without extracting again
        self.assertEqual(
            str(context.extraction_error), "the facts could not be extracted: an extractor raised RuntimeError: boom"
        )

    def test_an_extractor_that_raises_an_extraction_error_names_its_own_stage(self) -> None:
        def failing(project: object) -> Iterator[Fact]:
            raise ExtractionError("a CMake file", ValueError("unreadable"))

        with (
            temp_project({"CMakeLists.txt": ""}) as root,
            patch("project_validator.facts.structure.structure_facts", failing),
        ):
            context = make_context(root)
            with self.assertRaises(ExtractionError) as raised:
                context.facts  # noqa: B018 - the property is what raises
        self.assertEqual(
            str(raised.exception), "the facts could not be extracted: a CMake file raised ValueError: unreadable"
        )
        self.assertIsNone(make_context(root).extraction_error)


class SucceededTests(unittest.TestCase):
    def test_warnings_only_fail_in_strict_mode(self) -> None:
        reports = [Report(check=WARNING, result=Result.warned("hmm", cause="core-only"))]
        self.assertTrue(succeeded(reports))
        self.assertFalse(succeeded(reports, strict=True))


class ProductOnlyTests(unittest.TestCase):
    """`--require-tier core` (#934): the exit goes by product code alone."""

    def test_auxiliary_places_are_left_out_and_the_rest_decide(self) -> None:
        product = Placed(ecosystem="C++", unit=".", result=Result.warned("hmm", cause="core-only"))
        tests = Placed(ecosystem="C++", unit="tests", result=Result.failed("no"), auxiliary=("only in test code",))
        mixed = Report(check=WARNING, result=replace(Result.failed("no"), places=(product, tests)))
        self.assertEqual(
            product_only([mixed]),
            [
                replace(
                    mixed, result=replace(mixed.result, status=Status.WARN, causes=("core-only",), places=(product,))
                )
            ],
        )
        self.assertFalse(succeeded([mixed]))
        self.assertTrue(succeeded(product_only([mixed])))

    def test_a_check_judged_only_on_auxiliary_code_does_not_apply(self) -> None:
        tests = Placed(ecosystem="C++", unit="tests", result=Result.failed("no"), auxiliary=("only in test code",))
        alone = Report(check=WARNING, result=replace(Result.failed("no"), places=(tests,)))
        [left] = product_only([alone])
        self.assertEqual((left.result.status, left.result.places), (Status.SKIP, ()))

    def test_the_worst_product_place_decides_each_report(self) -> None:
        """By severity, not by name; a report of product code alone before it is kept, and so is the one after."""
        places = tuple(
            Placed(ecosystem=name, unit=".", result=Result(status=status, message="", causes=causes))
            for name, status, causes in (
                ("C++", Status.PASS, ()),
                ("CMake", Status.FAIL, ()),
                ("Shell", Status.WARN, ("core-only",)),
            )
        )
        tests = Placed(ecosystem="C++", unit="tests", result=Result.failed("no"), auxiliary=("only in test code",))
        product = Report(check=PASSING, result=Result.passed("ok"))
        mixed = Report(check=WARNING, result=replace(Result.failed("no"), places=(*places, tests)))
        self.assertEqual(
            [(report.result.status, len(report.result.places)) for report in product_only([product, mixed])],
            [(Status.PASS, 0), (Status.FAIL, 3)],
        )

    def test_a_report_of_product_code_alone_is_kept_as_it_is(self) -> None:
        unplaced = Report(check=PASSING, result=Result.failed("no"))
        self.assertEqual(product_only([unplaced]), [unplaced])
