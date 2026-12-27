"""The tooling score, version 1 (upstream #295): 100% means every quality gate that applies to each part of the
project is in place, and extra credit above 100% rewards complementary tools, once every gate is. Statuses and exit
codes do not change; the score is read from the reports alone."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

from project_validator.cli import EXIT_FAILURE, EXIT_FLOOR, EXIT_SUCCESS, EXIT_USAGE, main
from project_validator.core import Check, Detail, Placed, Result, Status
from project_validator.facts import Facts, Origin
from project_validator.facts.structure import SourceFile, Unit
from project_validator.losses import named_entries
from project_validator.policy import unread_action
from project_validator.runner import Report
from project_validator.score import (
    FLOOR,
    NOT_FOR_AUXILIARY,
    PENALTY,
    PRIORITY,
    SCORE_VERSION,
    Score,
    _rank,
    credit,
    family,
    priority_of,
    score,
    shortfalls,
    sizes,
    turned_down,
    unit_sizes,
)
from tests.support import FIXTURES, earlier_score, github_job, make_context, temp_project
from tests.test_cli import run_cli
from tests.test_output_schemas import schema_errors

PASS, WARN, FAIL, UNKNOWN, SKIP = Status.PASS, Status.WARN, Status.FAIL, Status.UNKNOWN, Status.SKIP


def _check(name: str) -> Check:
    return Check(name=name, description=f"what {name} asks", run=lambda _: Result.passed(""))


def place(
    status: Status,
    *tools: str,
    ecosystem: str = "C++",
    unit: str = ".",
    auxiliary: tuple[str, ...] = (),
    message: str = "",
    details: tuple[str, ...] = (),
) -> Placed:
    return Placed(
        ecosystem=ecosystem,
        unit=unit,
        result=Result(status=status, message=message, details=details, causes=_held(status)),
        tools=tools,
        auxiliary=auxiliary,
    )


def _held(status: Status) -> tuple[str, ...]:
    """A warning's cause: core but not the rest (`policy/causes.toml`)."""
    return ("core-only",) if status is Status.WARN else ()


def report(name: str, status: Status, *places: Placed) -> Report:
    result = Result(status=status, message=f"{name} {status}", places=places, causes=_held(status))
    return Report(check=_check(name), result=result)


def project_wide(name: str, status: Status, message: str = "") -> Report:
    result = Result(status=status, message=message or f"{name} {status}", causes=_held(status))
    return Report(check=_check(name), result=result)


# The gates that find defects most directly, which weigh the most (`PRIORITY`).
FIRST = (
    "ci-present",
    "compiler-warnings",
    "warnings-as-errors",
    "tests-run",
    "static-analysis",
    "coverage",
)


def first_gates(status: Status = PASS) -> list[Report]:
    """Every check of the highest priority, each with one core place (or project-wide, for checks of every project)."""
    return [
        project_wide(name, status) if name == "ci-present" else report(name, status, place(status)) for name in FIRST
    ]


def scored(*reports: Report | list[Report]) -> Score:
    flat: list[Report] = []
    for item in reports:
        flat.extend(item if isinstance(item, list) else [item])
    return score(flat)


class PercentTests(unittest.TestCase):
    """Base: the share of the applicable slots that are filled, pooled across the project."""

    def test_every_gate_in_place_is_100_percent(self) -> None:
        self.assertEqual(scored(first_gates()).percent, 100)

    def test_a_missing_gate_costs_its_share_of_the_slots(self) -> None:
        reports = [report("tests-run", PASS, place(PASS)), report("type-checking", FAIL, place(FAIL))]
        self.assertAlmostEqual(scored(reports).percent, 100 * 2 / 3.5)  # by their priorities (see `PRIORITY`)

    def test_a_warning_fills_half_a_slot(self) -> None:
        reports = [report("tests-run", PASS, place(PASS)), report("type-checking", WARN, place(WARN))]
        self.assertAlmostEqual(scored(reports).percent, 100 * (2 + 1.5 / 2) / 3.5)

    def test_a_gate_whose_tools_reach_part_of_the_code_fills_that_share(self) -> None:
        partial = Placed(ecosystem="Python", unit=".", result=Result(status=PASS, message="", share=0.5))
        reports = [report("tests-run", PASS, place(PASS)), report("type-checking", PASS, partial)]
        self.assertAlmostEqual(scored(reports).percent, 100 * (2 + 1.5 / 2) / 3.5)

    def test_an_error_stays_in_the_slots_and_fills_nothing(self) -> None:
        reports = [report("tests-run", PASS, place(PASS)), report("type-checking", UNKNOWN, place(UNKNOWN))]
        self.assertAlmostEqual(scored(reports).percent, 100 * 2 / 3.5)

    def test_a_pass_fills_whole_whatever_it_names(self) -> None:
        passed = Placed(ecosystem="C++", unit=".", result=Result(status=PASS, message="", causes=("core-only",)))
        (cell,) = scored(report("tests-run", PASS, passed)).cells
        self.assertEqual(cell.fill, 1.0)

    def test_a_skip_is_not_a_slot(self) -> None:
        reports = [report("tests-run", PASS, place(PASS)), report("type-checking", SKIP, place(SKIP))]
        self.assertEqual(scored(reports).percent, 100)

    def test_slots_are_pooled_so_a_small_part_weighs_its_size(self) -> None:
        """A one-gate data folder weighs one slot, not as much as the code with three."""
        reports = [
            report("tests-run", PASS, place(PASS), place(FAIL, ecosystem="Data")),
            report("type-checking", PASS, place(PASS)),
            report("sanitizers", PASS, place(PASS)),
        ]
        self.assertAlmostEqual(scored(reports).percent, 100 * 5 / 7)  # tests-run weighs 2 a slot, the others 1.5

    def test_auxiliary_slots_weigh_half(self) -> None:
        reports = [report("static-analysis", FAIL, place(PASS), place(FAIL, ecosystem="Python", auxiliary=("test",)))]
        self.assertAlmostEqual(scored(reports).percent, 100 * 1 / 1.5)

    def test_auxiliary_code_is_not_asked_for_the_product_only_gates(self) -> None:
        for check in ("tests-run", "coverage", "sanitizers", "fuzz-testing", "mutation-testing", "dependency-audit"):
            with self.subTest(check=check):
                self.assertIn(check, NOT_FOR_AUXILIARY)
                reports = [report(check, FAIL, place(PASS), place(FAIL, ecosystem="Python", auxiliary=("test",)))]
                self.assertEqual(scored(reports).percent, 100)

    def test_what_the_validator_finds_itself_can_take_points_away_but_never_add_them(self) -> None:
        """Only processes the project puts in place earn points. A check that passes because the validator itself
        found no defect is no slot; one that finds a defect is an unfilled slot, costing its share as a next step."""
        self.assertEqual(
            PENALTY,
            {"data-wellformed", "repository-hygiene", "committed-artifacts", "large-files", "ci-current"},
        )
        for name in PENALTY:
            with self.subTest(check=name):
                passing = scored(report("tests-run", FAIL, place(FAIL)), report(name, PASS, place(PASS)))
                self.assertEqual((passing.filled, passing.slots), (0, 2))  # tests-run's slot weighs 2
                for result in (Result.warned("found", cause="found"), Result.failed("found")):
                    finding = replace(report(name, result.status, place(result.status)), result=result)
                    found = scored(report("tests-run", PASS, place(PASS)), finding)
                    self.assertEqual((found.filled, found.slots), (2, 3))
                    self.assertEqual([step.check for step in found.next_steps], [name])
                warned = replace(report(name, WARN), result=Result.warned("found", cause="found"))
                self.assertEqual(scored(report("tests-run", FAIL, place(FAIL)), warned).filled, 0)  # never adds
        project = scored(report("tests-run", PASS, place(PASS)), project_wide("ci-current", FAIL))
        self.assertEqual((project.filled, project.slots), (2, 3))
        self.assertEqual(scored(report("tests-run", PASS, place(PASS)), project_wide("ci-current", PASS)).slots, 2)

    def test_a_finding_fills_the_share_of_its_own_items_without_a_defect(self) -> None:
        """3 of 4 files well formed: the slot fills 0.75 (#933)."""
        found = Placed(ecosystem="JSON", unit=".", result=Result(status=FAIL, message="1 of 4 files", floor=0.75))
        result = scored(report("tests-run", PASS, place(PASS)), report("data-wellformed", FAIL, found))
        self.assertEqual((result.filled, result.slots), (2.75, 3))
        self.assertEqual([step.check for step in result.next_steps], ["data-wellformed"])

    def test_project_wide_checks_are_one_slot_each(self) -> None:
        reports = [report("function-limits", PASS, place(PASS)), project_wide("security-policy", FAIL)]
        result = scored(reports)
        self.assertEqual((result.filled, result.slots), (1, 2))

    def test_nothing_to_score_is_100_percent(self) -> None:
        self.assertEqual(scored([]).percent, 100)


class ExtraCreditTests(unittest.TestCase):
    """Complementary tools earn extra credit, held until every gate is in place."""

    def test_credit_shows_tenths_below_one_point_and_whole_points_from_one(self) -> None:
        """The score and the views show it alike (#914)."""
        for value, said in ((0.25, "0.2"), (0.96, "1.0"), (1, "1"), (1.5, "1"), (2.0, "2"), (99.9999999, "100")):
            with self.subTest(value=value):
                self.assertEqual(credit(value), said)

    def test_a_second_distinct_tool_earns_a_quarter_slot(self) -> None:
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))]
        self.assertEqual(scored(reports).percent, 125)

    def test_a_third_earns_a_tenth_and_more_earn_nothing(self) -> None:
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck", "PVS-Studio", "Infer"))]
        self.assertEqual(scored(reports).percent, 135)

    def test_extra_credit_is_held_until_every_gate_is_in_place(self) -> None:
        reports = [
            report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck")),
            report("coverage", FAIL, place(FAIL)),
        ]
        result = scored(reports)
        self.assertEqual(result.percent, 50)
        self.assertEqual(result.held, 12.5)

    def test_only_complementary_gates_earn_extra_credit(self) -> None:
        """Two formatters, or two coverage tools, do not make a project stronger."""
        for check in ("code-formatting", "coverage", "mutation-testing", "tests-run"):
            with self.subTest(check=check):
                self.assertEqual(scored([report(check, PASS, place(PASS, "one", "two"))]).percent, 100)

    def test_tools_of_one_family_count_once(self) -> None:
        # As the tools are named: ruff's linter is `ruff check`, and its bandit rules are bundled in it.
        reports = [report("static-analysis", PASS, place(PASS, "ruff check", "flake8", "ruff's bandit rules"))]
        self.assertEqual(scored(reports).percent, 100)
        reports = [report("security-scanning", PASS, place(PASS, "golangci-lint's gosec", "golangci-lint's revive"))]
        self.assertEqual(scored(reports).percent, 100)

    def test_a_bundled_linter_belongs_to_its_bundle(self) -> None:
        self.assertEqual(family("golangci-lint's gosec"), "golangci-lint")
        self.assertEqual(family("flake8"), family("ruff check"))
        self.assertEqual(family("CodeQL"), "CodeQL")

    def test_extra_credit_scales_with_the_slot(self) -> None:
        reports = [
            report(
                "static-analysis",
                PASS,
                place(PASS, "clang-tidy"),
                place(PASS, "ruff", "mypy", ecosystem="Python", auxiliary=("test",)),
            )
        ]
        self.assertAlmostEqual(scored(reports).percent, 100 + 100 * 0.25 * 0.5 / 1.5)


class PriorityTests(unittest.TestCase):
    """A check's priority weighs its slots (upstream #492): the gates that find defects most directly count most, and
    the ones that find none (formatting, ignore files, a licence) least."""

    def test_the_gates_that_find_defects_weigh_most(self) -> None:
        self.assertEqual({PRIORITY[name] for name in FIRST}, {2.0})
        hardening = ("type-checking", "sanitizers", "fuzz-testing", "mutation-testing")
        self.assertEqual({PRIORITY[name] for name in hardening}, {1.5})  # mutants that survive are defects tests miss
        self.assertNotIn("function-limits", PRIORITY)
        self.assertEqual(priority_of("function-limits"), 1.0)

    def test_the_gates_that_find_no_defects_weigh_least(self) -> None:
        self.assertEqual({PRIORITY[name] for name in ("code-formatting", "vcs-ignore", "license")}, {0.5})
        self.assertLess(priority_of("code-formatting"), priority_of("static-analysis"))

    def test_a_checks_priority_multiplies_its_slots_weight(self) -> None:
        reports = [
            report("tests-run", PASS, place(PASS)),
            report("type-checking", FAIL, place(FAIL)),
            report("function-limits", FAIL, place(FAIL)),
            report("code-formatting", FAIL, place(FAIL)),
        ]
        found = scored(reports)
        self.assertEqual([cell.weight for cell in found.cells], [2.0, 1.5, 1.0, 0.5])
        self.assertAlmostEqual(found.percent, 100 * 2 / 5)

    def test_the_priority_weighs_auxiliary_and_project_slots_too(self) -> None:
        reports = [
            report("static-analysis", PASS, place(PASS), place(FAIL, ecosystem="Python", auxiliary=("test",))),
            project_wide("license", PASS),
        ]
        self.assertEqual([cell.weight for cell in scored(reports).cells], [2.0, 1.0, 0.5])


class NextStepTests(unittest.TestCase):
    def test_each_unfilled_slot_is_a_next_step_worth_its_points(self) -> None:
        reports = [
            report("tests-run", PASS, place(PASS)),
            report("coverage", FAIL, place(FAIL, message="no coverage", details=("run gcovr in CI",))),
            report("fuzz-testing", WARN, place(WARN)),
        ]
        steps = {step.check: step for step in scored(reports).next_steps}
        self.assertEqual(set(steps), {"coverage", "fuzz-testing"})
        self.assertAlmostEqual(steps["coverage"].points, 100 * 2 / 5.5)
        self.assertAlmostEqual(steps["fuzz-testing"].points, 100 * 1.5 / 2 / 5.5)
        self.assertEqual(steps["coverage"].message, "no coverage")
        self.assertEqual(steps["coverage"].hint, "run gcovr in CI")

    def test_the_steps_worth_most_come_first(self) -> None:
        reports = [
            report("fuzz-testing", FAIL, place(FAIL)),
            report("static-analysis", FAIL, place(PASS), place(FAIL, ecosystem="Python", auxiliary=("test",))),
            report("tests-run", FAIL, place(FAIL)),
            report("mutation-testing", WARN, place(WARN)),
        ]
        steps = [(step.check, step.tier) for step in scored(reports).next_steps]
        self.assertEqual(
            steps,
            [
                ("tests-run", "core"),
                ("fuzz-testing", "core"),
                ("static-analysis", "auxiliary"),
                ("mutation-testing", "core"),
            ],
        )

    def test_steps_worth_as_much_are_ordered_by_check_language_and_unit(self) -> None:
        reports = [
            report(
                "static-analysis", FAIL, place(FAIL, ecosystem="Python"), place(FAIL, unit="b"), place(FAIL, unit="a")
            ),
            report("coverage", FAIL, place(FAIL)),
        ]
        steps = [(step.check, step.ecosystem, step.unit) for step in scored(reports).next_steps]
        self.assertEqual(
            steps,
            [
                ("coverage", "C++", "."),
                ("static-analysis", "C++", "a"),
                ("static-analysis", "C++", "b"),
                ("static-analysis", "Python", "."),
            ],
        )

    def test_points_alike_to_six_places_tie(self) -> None:
        (step,) = scored(report("coverage", FAIL, place(FAIL))).next_steps

        def ranked(b: float, a: float) -> list[str]:
            steps = [replace(step, check="b", points=b), replace(step, check="a", points=a)]
            return [found.check for found in sorted(steps, key=_rank)]

        self.assertEqual(ranked(1.0000004, 1.0000001), ["a", "b"])
        self.assertEqual(ranked(1.4, 1.2), ["b", "a"])

    def test_a_next_step_says_what_to_do_where_and_what_it_is_worth(self) -> None:
        reports = [
            report("tests-run", PASS, place(PASS)),
            report("coverage", FAIL, place(FAIL, unit="lib", details=("run gcovr in CI",))),
        ]
        (step,) = scored(reports).next_steps
        self.assertEqual(step.describe(), "coverage (C++ in lib): +50 points; run gcovr in CI")
        self.assertEqual(step.describe(worth=False), "coverage (C++ in lib): run gcovr in CI")

    def test_a_project_wide_step_names_no_place(self) -> None:
        (step,) = scored([report("tests-run", PASS, place(PASS)), project_wide("license", FAIL)]).next_steps
        self.assertTrue(step.describe().startswith("license: +20 points"))
        self.assertEqual(step.describe(worth=False), "license")


# What `policy.unknown` writes for an unread action and an unread script, at their files and lines.
ACTION = Detail(
    "not read: the action some-org/lint@v1: its action.yml is not read: run with --fetch, or run the tool it runs in "
    "a plain `run:` step (.github/workflows/ci.yml:7:9 (jobs.check.steps[1]))",
    file=".github/workflows/ci.yml",
    line=7,
)
SCRIPT = Detail("not read: ci/check.sh: it is not a file (Makefile:3)", file="Makefile", line=3)
FETCHED = Detail("not read: the action o/a@v1: its action.yml is not read", file="ci.yml", line=7)


def unknown(*unread: str, ecosystem: str = "C++") -> Placed:
    return place(
        UNKNOWN, ecosystem=ecosystem, details=(*unread, "pass --allow-unknown to judge only what could be read")
    )


def each_kind_of_step() -> Score:
    """A step of each kind, most points first: an unread item, a slot in a unit, a slot with nothing to say, and a
    project-wide slot."""
    return scored(
        report("coverage", FAIL, place(FAIL, unit="lib", message="no coverage", details=("run gcovr",))),
        report("tests-run", UNKNOWN, unknown(FETCHED)),
        report("fuzz-testing", FAIL, place(FAIL)),
        project_wide("license", FAIL),
    )


def _unread_project_json() -> str:
    """`--score --format json` of a Python project whose only CI job runs an action the validator cannot read."""
    workflow = """\
        on: [push, pull_request]
        jobs:
          check:
            runs-on: ubuntu-latest
            steps:
              - uses: actions/checkout@v4
              - uses: some-org/lint-action@v1
        """
    files = {".github/workflows/ci.yml": workflow, "pyproject.toml": '[project]\nname = "p"\n', "p/a.py": "x = 1\n"}
    with (
        temp_project(files) as root,
        tempfile.TemporaryDirectory() as cache,
        mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}),
    ):
        return run_cli("--score", "--format", "json", str(root))[1]


class UnreadStepTests(unittest.TestCase):
    """Each unread item is one next step, worth the points of the slots it hides (upstream #586)."""

    def test_an_unread_item_is_one_step_worth_every_slot_it_hides(self) -> None:
        reports = [
            report("tests-run", UNKNOWN, unknown(ACTION)),
            report("coverage", UNKNOWN, unknown(ACTION)),
            report("fuzz-testing", UNKNOWN, unknown(ACTION, ecosystem="Python")),
            report("type-checking", PASS, place(PASS)),
        ]
        found = scored(reports)
        (step,) = found.next_steps
        self.assertAlmostEqual(step.points, 100 * sum(cell.weight for cell in found.cells[:3]) / found.slots)
        self.assertEqual((step.check, step.status, step.tier), ("", UNKNOWN, "core"))
        self.assertEqual(
            step.hides,
            ("check-tests-run--cpp--root", "check-coverage--cpp--root", "check-fuzz-testing--python--root"),
        )
        self.assertEqual(step.where, ".github/workflows/ci.yml:7")
        self.assertEqual(step.hint, "pass --fetch to read it")
        self.assertRegex(step.id, r"^step-unread-[0-9a-f]{12}$")
        self.assertTrue(step.describe().startswith("not read (.github/workflows/ci.yml:7): +78.6 points; the action "))
        self.assertIn("(jobs.check.steps[1])); pass --fetch to read it", step.describe())

    def test_two_unread_items_split_a_slot_s_points(self) -> None:
        found = scored(report("tests-run", UNKNOWN, unknown(ACTION, SCRIPT)), project_wide("license", FAIL))
        steps = found.next_steps
        tests_run, license_ = (100 * cell.weight / found.slots for cell in found.cells)
        self.assertEqual([step.check for step in steps], ["", "", "license"])
        self.assertEqual([step.points for step in steps], [tests_run / 2, tests_run / 2, license_])
        hints = {step.unread: step.hint for step in steps[:2]}
        self.assertEqual(hints[ACTION], "pass --fetch to read it")
        self.assertTrue(hints[SCRIPT].startswith("run the tool in a step the validator reads"))

    def test_an_error_with_nothing_unread_keeps_its_own_step(self) -> None:
        reports = [report("tests-run", UNKNOWN, place(UNKNOWN, message="facts could not be extracted"))]
        (step,) = scored(reports).next_steps
        self.assertEqual((step.check, step.unread, step.id), ("tests-run", "", "step-tests-run--cpp--root"))

    def test_the_steps_of_a_check_include_the_unread_items_hiding_its_slots(self) -> None:
        found = scored(
            report("tests-run", UNKNOWN, unknown(ACTION, SCRIPT)), report("coverage", FAIL, place(FAIL)), first_gates()
        )
        self.assertEqual({step.check for step in found.steps_for("tests-run")}, {""})
        self.assertEqual([step.check for step in found.steps_for("coverage")], ["coverage"])
        lost = sum(step.points for step in found.next_steps if step.unread)
        self.assertAlmostEqual(found.worth("tests-run"), lost)
        self.assertEqual(found.check_of(found.steps_for("tests-run")[0].hides[0]), "tests-run")
        self.assertEqual(scored().worth("tests-run"), 0)

    def test_only_another_repository_s_workflow_or_action_is_fetched(self) -> None:
        """`--fetch` reads other repositories' workflows and actions; a local one needs a readable step."""
        called = (
            "not read: job build: it calls the reusable workflow {}, which is not read (--fetch fetches it) (ci.yml)"
        )
        self.assertEqual(unread_action(called.format("o/r/.github/workflows/x.yml@v1")), "pass --fetch to read it")
        for local in (
            called.format("./.github/workflows/x.yml"),
            "not read: the action ./lint: its action.yml is not read",
        ):
            with self.subTest(local=local):
                self.assertTrue(unread_action(local).startswith("run the tool in a step the validator reads"))

    def test_an_unread_step_as_json(self) -> None:
        (step,) = scored(report("coverage", UNKNOWN, unknown(SCRIPT))).next_steps
        data = step.as_dict()
        self.assertEqual(data["unread"], {"text": str(SCRIPT), "file": "Makefile", "line": 3})
        self.assertEqual(
            (data["check"], data["place"], data["hides"]), ("", "check-coverage--cpp--root", [data["place"]])
        )
        self.assertEqual(schema_errors(data, "results", "next-step"), [])
        data = each_kind_of_step().next_steps[0].as_dict()
        self.assertEqual((data["ecosystem"], data["unit"], data["points"]), ("", "", 33.33))

    def test_a_project_with_one_unreadable_step_has_one_step_for_it(self) -> None:
        """The validator's JSON for a project whose only CI job runs an action it cannot read."""
        output = _unread_project_json()
        data = json.loads(output)
        self.assertEqual(schema_errors(data, "results"), [])
        found = data["score"]
        unread = [step for step in found["next_steps"] if step["unread"]]
        (step,) = unread
        self.assertEqual(step["unread"]["file"], ".github/workflows/ci.yml")
        self.assertIn("some-org/lint-action@v1", step["message"])
        self.assertIn("jobs.check.steps[1]", step["message"])
        self.assertEqual(step["hint"], "pass --fetch to read it")
        errors = [cell for cell in found["cells"] if cell["status"] == "UNKNOWN"]
        self.assertGreater(len(errors), 1)
        self.assertEqual(sorted(step["hides"]), sorted(cell["place"] for cell in errors))
        lost = sum(cell["weight"] - cell["filled"] for cell in errors)
        self.assertAlmostEqual(step["points"], 100 * lost / found["slots"], places=1)
        self.assertNotIn("UNKNOWN", [other["status"] for other in found["next_steps"] if not other["unread"]])


class SummaryTests(unittest.TestCase):
    def test_the_summary_is_the_percent_and_the_gates(self) -> None:
        reports = [*first_gates(), report("type-checking", FAIL, place(FAIL))]
        self.assertEqual(scored(reports).summary(), "88% · 6 of 7 gates in place")

    def test_the_gates_in_place_are_counted_of_all_of_them(self) -> None:
        """`1 gate`, not `1 of 1 gates`: the console and HTML views say it too."""
        one, failing = report("tests-run", PASS, place(PASS)), report("tests-run", FAIL, place(FAIL))
        said = [scored([found]).in_place() for found in (one, failing)]
        self.assertEqual(said, ["1 gate in place", "0 of 1 gate in place"])
        self.assertEqual(scored([*first_gates(), failing]).in_place(), "6 of 7 gates in place")
        self.assertEqual(scored(first_gates()).in_place(), "all 6 gates in place")

    def test_a_warning_slot_is_not_in_place(self) -> None:
        """In place is passing, as for `--require` (#935): a WARN fills half its slot and is no gate in place."""
        found = scored([*first_gates(), report("type-checking", WARN, place(WARN))])
        self.assertEqual(found.in_place(), "6 of 7 gates in place")

    def test_past_100_the_summary_shows_the_extra_credit(self) -> None:
        reports = [*first_gates(), report("type-checking", PASS, place(PASS, "mypy", "pyright"))]
        expected = "102% · all 7 gates in place, +2 extra credit"
        self.assertEqual(scored(reports).summary(), expected)

    def test_held_extra_credit_is_mentioned(self) -> None:
        reports = [
            report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck")),
            report("coverage", FAIL, place(FAIL)),
        ]
        self.assertIn("+12 extra credit held until every gate is in place", scored(reports).summary())

    def test_the_breakdown_is_by_language(self) -> None:
        reports = [
            report("tests-run", PASS, place(PASS), place(FAIL, ecosystem="Python")),
            project_wide("ci-present", PASS),
        ]
        self.assertEqual(scored(reports).breakdown(), {"C++": (2, 2), "Python": (0, 2), "": (2, 2)})

    def test_the_units_breakdown_is_by_unit(self) -> None:
        reports = [
            report("tests-run", PASS, place(PASS, unit="lib"), place(FAIL, unit="app"), place(PASS, unit="app")),
            project_wide("ci-present", PASS),
        ]
        found = scored(reports)
        self.assertEqual(found.units(), {"lib": (2, 2), "app": (2, 4), "": (2, 2)})
        self.assertTrue(found.several_units)
        self.assertEqual(found.as_dict()["units"], {"lib": [2, 2], "app": [2, 4], "": [2, 2]})

    def test_one_unit_is_not_several(self) -> None:
        self.assertFalse(scored(first_gates()).several_units)

    def test_as_json(self) -> None:
        data = scored(first_gates()).as_dict()
        self.assertEqual(data["version"], SCORE_VERSION)
        # 2: by size (#331); 3: findings only take away; 4: strength; 5: non-bug rules free; 6: ruff and flake8 one
        # family; 7: comments by rule; 8: no levels, priority weights (#492); 9: the gates that find defects weigh most,
        # and a language with no product lines the floor; 10: an unknown gate fills what was read (#478); 11: mutation
        # testing weighs 1.5; 12: a unit's slots weigh its share of the project's product lines (#483); 13: jscpd with
        # no threshold is a warning (#477); 14: rules wrong for test code are free there (#558); 15: UNKNOWN ranks below
        # FAIL (#929); 16: lines by cause (#930); 17: auxiliary code's FAIL is a FAIL at half weight (#934); 18: causes
        # from one table (#931); 19: a suppression counts once (#932); 20: every check full or penalty (#933); 21: lines
        # by the strongest tool (#937)
        self.assertEqual(SCORE_VERSION, "76")
        self.assertEqual(data["percent"], 100)
        self.assertFalse({"level", "level_name"} & set(data))
        self.assertEqual((data["filled"], data["slots"], data["extra"], data["held"]), (12, 12, 0, 0))
        cells = data["cells"]
        self.assertIsInstance(cells, list)
        self.assertEqual(len(cells) if isinstance(cells, list) else 0, 6)
        self.assertNotIn("level", cells[0] if isinstance(cells, list) else {})
        json.dumps(data)

    def test_a_next_step_as_json(self) -> None:
        (step,) = scored(report("coverage", FAIL, place(FAIL, details=("run gcovr in CI",)))).next_steps
        self.assertEqual(
            step.as_dict(),
            {
                "id": "step-coverage--cpp--root",
                "check": "coverage",
                "ecosystem": "C++",
                "unit": ".",
                "place": "check-coverage--cpp--root",
                "tier": "core",
                "status": "FAIL",
                "points": 100.0,
                "message": "",
                "hint": "run gcovr in CI",
                "unread": None,
                "hides": ["check-coverage--cpp--root"],
            },
        )


class CliTests(unittest.TestCase):
    def _run(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = main([*arguments])
        return code, output.getvalue()

    def test_the_score_is_appended_to_the_text_report(self) -> None:
        code, output = self._run("--score", "--color", "never", str(FIXTURES / "well_configured_python"))
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertRegex(output, r"Score: 1\d\d% · all \d+ gates in place")

    def test_json_holds_the_results_and_the_score(self) -> None:
        code, output = self._run("--score", "--format", "json", str(FIXTURES / "bare_python"))
        self.assertEqual(code, EXIT_FAILURE)
        data = json.loads(output)
        self.assertEqual(set(data), {"format", "version", "results", "score", "about", "notes"})
        self.assertLess(data["score"]["percent"], 100)

    def test_the_next_steps_are_listed(self) -> None:
        _, output = self._run("--score", "--color", "never", str(FIXTURES / "bare_python"))
        self.assertIn("Next steps:", output)


class GateTests(unittest.TestCase):
    """`--require` and `--min-completeness` (upstream #295, #492): opt-in floors that fail the run when it is below
    them; without them the exit code is the statuses' alone. `--require` goes by status (#935)."""

    def _short(self, *reports: Report | list[Report], **floors: Any) -> list[str]:
        flat = [found for item in reports for found in (item if isinstance(item, list) else [item])]
        return shortfalls(score(flat), flat, **floors)

    def test_a_score_at_or_above_the_floors_falls_short_of_nothing(self) -> None:
        self.assertEqual(self._short(first_gates(), require=FIRST, min_completeness=100), [])
        self.assertEqual(self._short(first_gates()), [])

    def test_a_required_check_needs_every_slot_to_pass(self) -> None:
        analysis = report(
            "static-analysis",
            FAIL,
            place(PASS),
            place(FAIL, unit="lib"),
            place(WARN, unit="app"),
            place(PASS, ecosystem="Python"),
            place(PASS, ecosystem="Python", auxiliary=("test",)),
        )
        coverage = report("coverage", FAIL, place(FAIL))
        self.assertEqual(
            self._short(analysis, coverage, require=("static-analysis",)),
            ["static-analysis: 2 of 5 slots not in place"],
        )
        self.assertEqual(
            self._short(analysis, coverage, require=("coverage", "static-analysis")),
            ["coverage: 1 slot not in place", "static-analysis: 2 of 5 slots not in place"],
        )

    def test_a_passing_slot_with_only_weak_tools_is_not_in_place(self) -> None:
        """A turned-down tool warns (#931); only the required check's weak slots count."""
        analysis = report(
            "static-analysis", FAIL, place(PASS, "weak"), place(FAIL, unit="lib"), place(PASS, unit="app")
        )
        other = report("type-checking", PASS, place(PASS, "weak"), place(PASS, "weak", unit="lib"))
        reports = turned_down([analysis, other], {"weak": 0.1})
        self.assertEqual(
            reports[1].result.places[0].result.message, "its tools are turned off more than half (strength 0.10)"
        )
        said = turned_down([report("x", PASS, place(PASS, "weak", message="ok"))], {"weak": 0.1})
        self.assertEqual(
            said[0].result.places[0].result.message, "ok; its tools are turned off more than half (strength 0.10)"
        )
        self.assertEqual(
            shortfalls(score(reports), reports, require=("static-analysis",)),
            ["static-analysis: 2 of 3 slots not in place"],
        )

    def test_a_tier_selection_leaves_auxiliary_code_out(self) -> None:
        """`--require-tier core` (#934): auxiliary slots, failing or only weak, decide nothing."""
        analysis = report(
            "static-analysis",
            FAIL,
            place(PASS),
            place(FAIL, ecosystem="Python", auxiliary=("test",)),
            place(PASS, "weak", ecosystem="Shell", auxiliary=("test",)),
        )
        reports = turned_down([analysis], {"weak": 0.1})
        weak, required = score(reports), ("static-analysis",)
        self.assertEqual(shortfalls(weak, reports, require=required), ["static-analysis: 2 of 3 slots not in place"])
        self.assertEqual(shortfalls(weak, reports, require=required, product=True), [])

    def test_a_required_check_that_applies_nowhere_is_met(self) -> None:
        found = [*first_gates(), report("fuzz-testing", SKIP, place(SKIP))]
        self.assertEqual(self._short(found, require=("fuzz-testing", "sanitizers")), [])

    def test_a_required_check_the_score_leaves_out_goes_by_its_status(self) -> None:
        """A finding that fails, or one that warns, has no filled slot either way; its status decides."""
        for status, expected in (
            (FAIL, ["large-files: 1 slot not in place"]),
            (WARN, ["large-files: 1 slot not in place"]),
            (PASS, []),
        ):
            with self.subTest(status=status):
                self.assertEqual(self._short(project_wide("large-files", status), require=("large-files",)), expected)

    def test_an_unknown_slot_is_not_in_place(self) -> None:
        found = report("tests-run", UNKNOWN, place(PASS), place(UNKNOWN, unit="lib"))
        self.assertEqual(self._short(found, require=("tests-run",)), ["tests-run: 1 of 2 slots not in place"])

    def test_the_share_of_the_gates_in_place_is_the_completeness(self) -> None:
        missing = [*first_gates(), report("type-checking", FAIL, place(FAIL))]
        self.assertEqual(self._short(missing, min_completeness=88.8), [])
        self.assertEqual(
            self._short(missing, min_completeness=89, require=("type-checking",)),
            [
                "type-checking: 1 slot not in place",
                "the score, 88.89% without extra credit, is below --min-completeness 89",
            ],
        )

    def test_extra_credit_is_no_completeness(self) -> None:
        extra = [*first_gates(), report("type-checking", PASS, place(PASS, "mypy", "pyright"))]
        self.assertGreater(scored(extra).percent, 100)
        self.assertEqual(self._short(extra, min_completeness=100), [])


class GateCliTests(unittest.TestCase):
    def _run(self, *arguments: str) -> tuple[int, str]:
        errors = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            code = main([*arguments])
        return code, errors.getvalue()

    def test_a_score_below_a_floor_fails_a_run_that_passes(self) -> None:
        project = str(FIXTURES / "bare_python")
        only = ("--only", "dependency-management")
        self.assertEqual(self._run(*only, project)[0], EXIT_SUCCESS)
        self.assertEqual(self._run(*only, "--min-completeness", "50", project)[0], EXIT_SUCCESS)
        code, errors = self._run(*only, "--require", "dependency-management", project)
        self.assertEqual(code, EXIT_FLOOR)
        self.assertIn("score below its floor: dependency-management: 1 slot not in place", errors)

    def test_strict_fails_a_run_that_only_warns(self) -> None:
        project = str(FIXTURES / "bare_python")
        only = ("--only", "dependency-management")  # declared but not locked: WARN
        self.assertEqual(self._run(*only, project)[0], EXIT_SUCCESS)
        self.assertEqual(self._run(*only, "--strict", project)[0], EXIT_FAILURE)

    def test_a_missed_floor_exits_3_and_a_failing_check_alone_1(self) -> None:
        """#555: a CI gate on the floor tells a missed floor from a failing check without reading stderr."""
        project = str(FIXTURES / "bare_python")
        only = ("--only", "dependency-management,license")
        self.assertEqual(self._run(*only, project)[0], EXIT_FAILURE)
        self.assertEqual(self._run(*only, "--min-completeness", "10", project)[0], EXIT_FAILURE)
        code, errors = self._run(*only, "--min-completeness", "90", project)
        self.assertEqual(code, EXIT_FLOOR)
        self.assertRegex(errors, r"score below its floor: the score, [\d.]+% without extra credit, is below")

    def test_a_complete_project_meets_every_floor(self) -> None:
        project = str(FIXTURES / "well_configured_python")
        code, errors = self._run(
            "--require", "tests-run,coverage", "--require", "license", "--min-completeness", "100", project
        )
        self.assertEqual((code, errors), (EXIT_SUCCESS, ""))

    def test_a_required_check_that_does_not_apply_is_met(self) -> None:
        code, errors = self._run("--require", "sanitizers", str(FIXTURES / "well_configured_python"))
        self.assertEqual((code, errors), (EXIT_SUCCESS, ""))

    def test_the_checks_left_out_are_recorded_and_named(self) -> None:
        """#935: `--only` and `--skip` are lists given on the command line, like `--exclude`."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            main(
                [
                    "--only",
                    "license,coverage",
                    "--skip",
                    "coverage",
                    "--format",
                    "json",
                    "--score",
                    str(FIXTURES / "bare_python"),
                ]
            )
        scope = json.loads(output.getvalue())["score"]["scope"]
        self.assertEqual(scope["command line"], {"--only": ["license", "coverage"], "--skip": ["coverage"]})
        self.assertIn("--skip coverage: given on the command line, not from the repository", named_entries(scope))

    def test_the_lists_given_are_recorded_together_and_none_without_any(self) -> None:
        project = str(FIXTURES / "bare_python")
        plain = json.loads(run_cli("--only", "license", "--format", "json", "--score", project)[1])
        given = ("--only", "license", "--exclude", "docs", "--format", "json", "--score", project)
        both = json.loads(run_cli(*given)[1])
        self.assertEqual(plain["score"]["scope"]["command line"], {"--only": ["license"]})
        self.assertEqual(both["score"]["scope"]["command line"], {"--exclude": ["docs"], "--only": ["license"]})
        bare = json.loads(run_cli("--format", "json", "--score", project)[1])
        self.assertNotIn("scope", bare["score"])

    def test_a_list_given_names_each_of_its_entries(self) -> None:
        scope = {"command line": {"--only": ["license", "coverage"], "--skip": "coverage"}}
        self.assertEqual(
            named_entries(scope),
            [
                "--only license coverage: given on the command line, not from the repository",
                "--skip : given on the command line, not from the repository",  # not a list: no names
            ],
        )

    def test_progress_is_shown_on_a_terminal(self) -> None:
        events: list[object] = []
        terminal = mock.patch("sys.stderr.isatty", return_value=True)
        view = mock.patch("project_validator.cli.ProgressView", return_value=contextlib.nullcontext(events.append))
        rich = mock.patch("project_validator.views.console.available", return_value=True)
        with terminal, view, rich, contextlib.redirect_stdout(io.StringIO()):
            main(["--only", "license", str(FIXTURES / "bare_python")])
        self.assertTrue(events)

    def test_a_tier_selection_decides_the_exit_by_product_code_and_is_recorded(self) -> None:
        """#934: the shell script `--auxiliary` names fails, and still shows; only the exit leaves it out."""
        files = {
            "pyproject.toml": "[project]\nname = 'a'\nversion = '1'\n",
            "src/a/__init__.py": "x = 1\n" * 6,
            "tools/gen.sh": "#!/bin/sh\necho hi\n",
            **github_job("ubuntu-latest", "ruff format --check ."),
        }
        given = ("--only", "code-formatting", "--auxiliary", "tools/", "--format", "json", "--score")
        with temp_project(files) as root:
            self.assertEqual(self._run(*given, str(root))[0], EXIT_FAILURE)
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                code = main([*given, "--require-tier", "core", str(root)])
        found = json.loads(output.getvalue())
        self.assertEqual((code, found["results"][0]["status"]), (EXIT_SUCCESS, "FAIL"))
        self.assertEqual(found["score"]["scope"]["command line"]["--require-tier"], ["core"])

    def test_the_json_names_a_place_of_auxiliary_code_apart(self) -> None:
        """#934: a unit's auxiliary code has an id of its own."""
        files = {"build.gradle": "plugins { id 'java' }\n", "src/main/java/A.java": "class A {}\n", "tools/B.kt": ""}
        with temp_project(files) as root:
            given = ("--only", "static-analysis", "--auxiliary", "kotlin", "--format", "json", str(root))
            found = json.loads(run_cli(*given)[1])
        ids = [place["id"] for place in found["results"][0]["places"]]
        self.assertEqual(ids, ["check-static-analysis--jvm--root", "check-static-analysis--jvm--root--auxiliary"])

    def test_a_tier_selection_decides_the_floors_by_product_code(self) -> None:
        """#934: a check `--require` names is in place when only auxiliary code misses it."""
        files = {
            "pyproject.toml": "[project]\nname = 'a'\nversion = '1'\n",
            "src/a/__init__.py": "x = 1\n" * 6,
            "tools/gen.sh": "#!/bin/sh\necho hi\n",
            **github_job("ubuntu-latest", "ruff format --check ."),
        }
        given = ("--only", "code-formatting", "--auxiliary", "tools/", "--require", "code-formatting")
        with temp_project(files) as root:
            code, errors = self._run(*given, str(root))
            self.assertEqual((code, self._run(*given, "--require-tier", "core", str(root))[0]), (3, 0))
        self.assertIn("score below its floor: code-formatting", errors)

    def test_runs_that_judged_other_checks_are_not_compared(self) -> None:
        project = str(FIXTURES / "bare_python")
        with tempfile.TemporaryDirectory() as folder:
            before = earlier_score(folder, "--only", "license", project)
            code, errors = self._run("--only", "license,ci-present", "--compare", str(before), project)
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("the two runs judged different code", errors)

    def test_runs_that_judged_other_code_are_refused_as_a_usage_error(self) -> None:
        """Other `--auxiliary` or `--exclude` lists than the earlier run's: a usage error, no traceback (#865)."""
        project = str(FIXTURES / "bare_python")
        with tempfile.TemporaryDirectory() as folder:
            before = earlier_score(folder, project)
            for given in (("--auxiliary", "dist/"), ("--exclude", "dist/")):
                with self.subTest(given=given):
                    code, errors = self._run(*given, "--compare", str(before), project)
                    self.assertEqual(code, EXIT_USAGE)
                    self.assertIn("the two runs judged different code", errors)

    def test_a_required_check_must_be_known_and_run(self) -> None:
        project = str(FIXTURES / "well_configured_python")
        code, errors = self._run("--require", "tests-run,no-such-check", project)
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("unknown check: no-such-check", errors)
        code, errors = self._run("--only", "license", "--require", "tests-run,coverage", project)
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("--require names checks that do not run: coverage, tests-run", errors)

    def test_the_floors_are_checked_against_their_range(self) -> None:
        for arguments in (("--min-completeness", "101"), ("--min-completeness", "most")):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as raised:
                self._run(*arguments, str(FIXTURES / "bare_python"))
            self.assertEqual(raised.exception.code, EXIT_USAGE)

    def test_a_floor_needs_a_score(self) -> None:
        for dump in ("--facts", "--map", "--answers", "--tui"):
            with self.subTest(dump=dump):
                code, errors = self._run(dump, "--require", "license", str(FIXTURES / "bare_python"))
                self.assertEqual(code, EXIT_USAGE)
                self.assertIn(f"--require and --min-completeness need the analysis, not {dump}", errors)


if __name__ == "__main__":
    unittest.main()


SIZES = {("Rust", "."): 0.95, ("Shell", "."): 0.05}


class AuxiliaryPlaceIdTests(unittest.TestCase):
    """#934: an auxiliary place's slots name its own place, apart from its unit's product code."""

    def test_each_slot_of_auxiliary_code_names_its_place(self) -> None:
        from project_validator.losses import losses

        found = score([report("static-analysis", FAIL, place(FAIL, auxiliary=("tests",)))])
        aux = "check-static-analysis--cpp--root--auxiliary"
        found_json = json.loads(json.dumps(found.as_dict()))
        [cell], [step] = found_json["cells"], found_json["next_steps"]
        self.assertEqual((cell["place"], step["place"], step["id"]), (aux, aux, aux.replace("check-", "step-", 1)))
        self.assertEqual({lost.as_dict()["place"] for each in losses(found) for lost in each.slots}, {aux})

    def test_a_lost_slot_says_its_place_points_and_detail(self) -> None:
        from project_validator.losses import Lost

        lost = Lost(
            check="lint", ecosystem="C++", unit=".", tier="auxiliary", points=1.23456, detail="clang-tidy at 0.5"
        )
        self.assertEqual(
            lost.as_dict(),
            {
                "check": "lint",
                "ecosystem": "C++",
                "unit": ".",
                "place": "check-lint--cpp--root--auxiliary",
                "points": 1.23,
                "detail": "clang-tidy at 0.5",
            },
        )


class ReportCellsTests(unittest.TestCase):
    def test_a_place_left_out_leaves_the_places_after_it(self) -> None:
        """A skipped place, or a penalty check's passing one, is no slot; the places after it still are."""
        skipped = report("static-analysis", FAIL, place(SKIP, unit="a"), place(FAIL, unit="b"))
        found = report("data-wellformed", FAIL, place(PASS, unit="a"), place(FAIL, unit="b"))
        self.assertEqual([cell.unit for cell in score([skipped, found]).cells], ["b", "b"])


class SizeTests(unittest.TestCase):
    """Each language's slots weigh its share of its unit's product lines, at least 10% (upstream #331). Project slots
    are unchanged; auxiliary ones weigh half, never more than the language's core slots."""

    def test_a_unit_split_into_product_and_auxiliary_code_weighs_each_its_part(self) -> None:
        """#934: Rust's product code (0.8 of its lines) and its auxiliary code (0.2) share Rust's size."""
        product = replace(place(PASS, ecosystem="Rust"), part=0.8)
        aux = replace(place(FAIL, ecosystem="Rust", auxiliary=("tooling",)), part=0.2)
        cells = score([report("static-analysis", FAIL, product, aux)], sizes=SIZES).cells
        self.assertEqual([round(cell.size, 2) for cell in cells], [0.76, 0.19])

    def test_a_small_languages_gap_costs_less_than_the_main_ones(self) -> None:
        rust_gap = [report("static-analysis", FAIL, place(FAIL, ecosystem="Rust"), place(PASS, ecosystem="Shell"))]
        shell_gap = [report("static-analysis", FAIL, place(PASS, ecosystem="Rust"), place(FAIL, ecosystem="Shell"))]
        self.assertEqual(round(score(rust_gap, sizes=SIZES).percent), 10)  # 0.1 of 1.05
        self.assertEqual(round(score(shell_gap, sizes=SIZES).percent), 90)
        [step] = score(shell_gap, sizes=SIZES).next_steps
        [bigger] = score(rust_gap, sizes=SIZES).next_steps
        self.assertLess(step.points, bigger.points)

    def test_a_tiny_share_still_weighs_the_floor(self) -> None:
        cells = score([report("tests-run", PASS, place(PASS, ecosystem="Shell"))], sizes={("Shell", "."): 0.001}).cells
        self.assertEqual(cells[0].weight, FLOOR * PRIORITY["tests-run"])

    def test_project_and_auxiliary_slots_and_a_single_language_score_as_before(self) -> None:
        reports = [
            project_wide("ci-present", PASS),
            report("static-analysis", FAIL, place(FAIL, auxiliary=("tooling",))),
        ]
        weights = [cell.weight for cell in score(reports, sizes={("C++", "."): 0.6}).cells]
        self.assertEqual(weights, [2.0, 1.0])
        alone = [report("tests-run", PASS, place(PASS)), report("coverage", FAIL, place(FAIL))]
        self.assertEqual(scored(alone).percent, score(alone, sizes={("C++", "."): 1.0}).percent)

    def test_every_slot_must_still_be_filled_for_100_percent(self) -> None:
        reports = [report("tests-run", PASS, place(PASS, ecosystem="Rust"), place(WARN, ecosystem="Shell"))]
        self.assertLess(score(reports, sizes=SIZES).percent, 100)

    def test_a_languages_share_is_of_its_units_product_lines(self) -> None:
        files = {
            "Cargo.toml": "[package]\nname = 'app'\n",
            "src/main.rs": "fn main() {}\n" * 18,
            "build.sh": "echo hi\n",
            "tests/check.sh": "echo test\n" * 100,  # test code: not the product's
        }
        with temp_project(files) as root:
            shares = sizes(make_context(root).facts)
        # 18 lines of Rust, 1 of Shell and Cargo.toml's 2 of TOML (the Data format): a format's lines count too.
        found = {key: round(share, 3) for key, share in shares.items()}
        self.assertEqual(found, {("Rust", "."): 0.857, ("Shell", "."): 0.048, ("Data", "."): 0.095})

    def test_a_language_with_no_product_lines_has_no_share(self) -> None:
        """Test data in a format the product doesn't use (XML fixtures) weighs the floor, not a full slot."""
        files = {"Cargo.toml": "[package]\nname = 'app'\n", "src/main.rs": "fn main() {}\n" * 18}
        files["tests/check.sh"] = "echo test\n" * 100
        with temp_project(files) as root:
            shares = sizes(make_context(root).facts)
        self.assertEqual(shares[("Shell", ".")], 0.0)
        cells = score([report("tests-run", FAIL, place(FAIL, ecosystem="Shell"))], sizes=shares).cells
        self.assertEqual(cells[0].weight, FLOOR * PRIORITY["tests-run"])

    def test_a_format_its_probe_finds_only_in_tests_has_no_share(self) -> None:
        """Test fixtures an ecosystem finds by its own probe (XSLT), not by suffix, count for no language."""
        files = {"Cargo.toml": "[package]\nname = 'app'\n", "src/main.rs": "fn main() {}\n" * 18}
        files["tests/data/flatten.xsl"] = '<xsl:stylesheet version="1.0"/>\n'
        with temp_project(files) as root:
            shares = sizes(make_context(root).facts)
        self.assertEqual(shares[("XML schemas", ".")], 0.0)
        files["src/style.xsl"] = files.pop("tests/data/flatten.xsl")
        with temp_project(files) as root:
            self.assertNotIn(("XML schemas", "."), sizes(make_context(root).facts))  # the product's: in full, as before

    def test_an_auxiliary_slot_never_weighs_more_than_the_product_s_would(self) -> None:
        """Naming test data auxiliary must not make its gaps cost more than leaving it as the product."""
        aux = place(FAIL, ecosystem="Shell", auxiliary=("test",))
        reports = [report("static-analysis", FAIL, place(FAIL, ecosystem="Rust"), place(FAIL, ecosystem="Shell"), aux)]
        weights = [cell.weight for cell in score(reports, sizes={("Rust", "."): 1.0, ("Shell", "."): 0.0}).cells]
        self.assertEqual(weights, [2.0, FLOOR * 2, FLOOR * 2])
        self.assertEqual(score(reports, sizes={("Rust", "."): 0.4, ("Shell", "."): 0.6}).cells[2].weight, 1.0)

    def test_a_unit_whose_files_hold_no_lines_has_no_sizes(self) -> None:
        with temp_project({"src/main.rs": "", "Cargo.toml": ""}) as root:
            self.assertEqual(sizes(make_context(root).facts), {})

    def test_the_run_weighs_each_languages_slots_by_its_size(self) -> None:
        files = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "int x;\n" * 98, "src/build.sh": "echo hi\n"}
        with temp_project(files) as root:
            _, output, _ = run_cli("--score", "--format", "json", str(root))
        cells = json.loads(output)["score"]["cells"]
        weights = {cell["ecosystem"]: cell["weight"] / priority_of(cell["check"]) for cell in cells}
        self.assertEqual(weights["Shell"], FLOOR)  # 1 of 100 lines
        self.assertGreater(weights["C++"], 0.9)


UNITS = {".": 0.95, "web": 0.05}
# A product of 99 lines (97 of Rust, Cargo.toml's 2) and a JavaScript unit of 2 (#483).
TWO_UNITS = {
    "Cargo.toml": "[package]\nname = 'app'\n",
    "src/main.rs": "fn main() {}\n" * 97,
    "web/package.json": '{"name": "web"}\n',
    "web/src/index.js": "x = 1;\n",
}


class UnitSizeTests(unittest.TestCase):
    """Each unit's slots also weigh its share of the project's product lines, at least the floor (upstream #483).
    Project slots are unchanged; an auxiliary slot never weighs more than its language's core slot would."""

    def test_a_small_units_gap_costs_less_than_the_products(self) -> None:
        app_gap = [report("tests-run", FAIL, place(FAIL), place(PASS, unit="web"))]
        web_gap = [report("tests-run", FAIL, place(PASS), place(FAIL, unit="web"))]
        self.assertEqual(round(score(app_gap, units=UNITS).percent), 10)  # 0.1 of 1.05
        self.assertEqual(round(score(web_gap, units=UNITS).percent), 90)
        [step] = score(web_gap, units=UNITS).next_steps
        [bigger] = score(app_gap, units=UNITS).next_steps
        self.assertLess(step.points, bigger.points)

    def test_a_units_share_multiplies_its_languages_and_each_has_the_floor(self) -> None:
        reports = [report("tests-run", PASS, place(PASS, ecosystem="Shell", unit="web"))]
        [cell] = score(reports, sizes={("Shell", "web"): 0.5}, units={"web": 0.4}).cells
        self.assertAlmostEqual(cell.weight, 0.5 * 0.4 * PRIORITY["tests-run"])
        [tiny] = score(reports, sizes={("Shell", "web"): 0.001}, units={"web": 0.001}).cells
        self.assertAlmostEqual(tiny.weight, FLOOR * FLOOR * PRIORITY["tests-run"])

    def test_project_slots_and_a_single_unit_score_as_before(self) -> None:
        reports = [project_wide("ci-present", PASS), report("tests-run", PASS, place(PASS, unit="web"))]
        self.assertEqual(score(reports, units={"web": 0.3}).cells[0].weight, 2.0)
        alone = [report("tests-run", PASS, place(PASS)), report("coverage", FAIL, place(FAIL))]
        self.assertEqual(scored(alone).percent, score(alone, units={".": 1.0}).percent)

    def test_an_auxiliary_slot_never_weighs_more_than_its_languages_core_slot(self) -> None:
        core = place(FAIL, ecosystem="Shell", unit="web")
        aux = place(FAIL, ecosystem="Shell", unit="web", auxiliary=("test",))
        weights = [
            cell.weight for cell in score([report("static-analysis", FAIL, core, aux)], units={"web": 0.2}).cells
        ]
        self.assertEqual([round(weight, 6) for weight in weights], [0.4, 0.2])

    def test_a_units_share_is_of_the_projects_product_lines(self) -> None:
        files = {**TWO_UNITS, "tools/package.json": '{"name": "t"}\n', "tools/index.js": "y = 2;\n" * 50}
        with temp_project(files) as root:
            shares = unit_sizes(make_context(root).facts)
        # The tooling unit's 51 lines are not the product's: it weighs the floor.
        self.assertEqual(
            {unit: round(share, 3) for unit, share in shares.items()}, {".": 0.98, "web": 0.02, "tools": 0}
        )

    def test_sources_outside_every_unit_count_for_the_root_even_with_no_root_unit(self) -> None:
        """Facts as a reader may give them: a unit `web` only, a language no ecosystem labels first."""
        sources = (("notes.zz", "Nonesuch", 50), ("root.c", "C", 10), ("web/a.c", "C", 30))
        facts = Facts(
            (
                *(
                    SourceFile(origin=Origin(path=path), language=language, lines=lines)
                    for path, language, lines in sources
                ),
                Unit(origin=Origin(path="web"), build_systems=(), languages=frozenset({"C"})),
            )
        )
        self.assertEqual(unit_sizes(facts), {"web": 0.75, ".": 0.25})
        self.assertEqual(sizes(facts), {("C", "web"): 1.0, ("C", "."): 1.0})
        alone = Facts((SourceFile(origin=Origin(path="a.c"), language="C", lines=4),))
        self.assertEqual(unit_sizes(alone), {".": 1.0})

    def test_test_data_content_has_a_floor_share_in_its_own_unit(self) -> None:
        """XSLT found in `tests` (its own name tells) and in a unit's tests: no product lines, the floor."""
        files = {"web/package.json": '{"name": "w"}\n', "web/index.js": "x = 1;\n" * 4}
        files |= {
            "web/tests/f.xsl": '<xsl:stylesheet version="1.0"/>\n',
            "tests/g.xsl": '<xsl:stylesheet version="1.0"/>\n',
        }
        files["main.c"] = "int main(void) { return 0; }\n"
        with temp_project(files) as root:
            shares = sizes(make_context(root).facts)
        self.assertEqual((shares[("XML schemas", "web")], shares[("XML schemas", ".")]), (0.0, 0.0))

    def test_a_project_with_no_product_lines_has_no_unit_shares(self) -> None:
        with temp_project({"src/main.rs": "", "Cargo.toml": ""}) as root:
            self.assertEqual(unit_sizes(make_context(root).facts), {})

    def test_the_run_weighs_each_units_slots_by_its_size(self) -> None:
        with temp_project(TWO_UNITS) as root:
            _, output, _ = run_cli("--score", "--format", "json", str(root))
        cells = [cell for cell in json.loads(output)["score"]["cells"] if cell["tier"] == "core"]
        weights = {(cell["ecosystem"], cell["unit"]): cell["weight"] / priority_of(cell["check"]) for cell in cells}
        self.assertAlmostEqual(weights[("JavaScript", "web")], 0.5 * FLOOR)  # half of a unit of 2 of 101 lines
        self.assertGreater(weights[("Rust", ".")], 0.9)


_LINT = """on: [push, pull_request]
jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: ruff check .
        continue-on-error: true
      - run: taplo check
"""
_LABELLER = """on:
  pull_request_target:
    types: [labeled]
jobs:
  label:
    runs-on: ubuntu-latest
    steps:
      - uses: someone/labeller@v1
"""


class UnknownFloorTests(unittest.TestCase):
    """An unknown gate fills at least what the known facts earn (upstream #478), so deleting an unreadable workflow
    never raises the score."""

    def _scored(self, files: dict[str, str]) -> dict[str, Any]:
        with temp_project(files) as root:
            _, output, _ = run_cli("--score", "--format", "json", str(root))
        found: dict[str, Any] = json.loads(output)["score"]
        return found

    def test_deleting_an_unreadable_workflow_never_raises_the_score(self) -> None:
        files = {"pyproject.toml": "[project]\nname = 'app'\n", "src/app/__init__.py": "x = 1\n"}
        files[".github/workflows/ci.yml"] = _LINT
        without = self._scored(files)
        with_labeller = self._scored({**files, ".github/workflows/label.yml": _LABELLER})
        cells = {cell["check"]: cell for cell in with_labeller["cells"]}
        # A labeller (only on labelling) checks no change, so what it runs hides nothing (upstream #587): the gate is
        # judged on the advisory ruff run, which is not in effect.
        self.assertEqual(cells["static-analysis"]["status"], "FAIL")
        self.assertEqual(with_labeller["percent"], without["percent"])

    def test_an_unknown_slot_fills_its_floor_and_lacks_the_rest_as_unknown(self) -> None:
        unknown = Result(status=UNKNOWN, message="not known", floor=0.5)
        [cell] = scored(report("tests-run", UNKNOWN, Placed(ecosystem="C++", unit=".", result=unknown))).cells
        self.assertEqual(cell.filled, 1.0)  # half of its 2 slots
        self.assertEqual({cause: lost for cause, lost in cell.lacks() if lost}, {"unknown": 1.0})
