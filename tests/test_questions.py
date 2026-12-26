"""The coverage question, answered from facts, and the coverage policy that judges the answers."""

from __future__ import annotations

import unittest
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from typing import cast
from unittest import mock

from project_validator.checks.coverage import coverage
from project_validator.components import forget
from project_validator.core import Result, Status
from project_validator.ecosystems import isolated_registry, register
from project_validator.facts import Command, Facts, Origin, Unknown, tools
from project_validator.facts.coverage import COVERAGE, Granularity, Rung, coverage_tool, measured, reported, rung_of
from project_validator.facts.jobs import Job, Toolchain
from project_validator.facts.structure import Unit
from project_validator.facts.testing import TestedThrough
from project_validator.facts.tools import InertRun, Run, Tool, ToolRun
from project_validator.policy.coverage import judge_coverage, required_coverage
from project_validator.questions import (
    FORMATS,
    LANGUAGES,
    Answer,
    answer_dict,
    known_questions,
    units_of,
    unknowns_for,
    unread_commands,
)
from project_validator.questions.answers import answers
from project_validator.questions.coverage import coverage_answer
from project_validator.questions.platforms import platform_answer
from project_validator.questions.testing import _bound
from project_validator.questions.tooling import ToolAnswer
from tests.support import FORMAT_ECOSYSTEM, calls, github_job, make_context, temp_project

ORIGIN = Origin(path="ci.yml", at=("jobs", "test"))


class AnswerDictTests(unittest.TestCase):
    def test_every_answer_starts_with_its_language_unit_and_verdict(self) -> None:
        answer = coverage_answer("Lang", Facts(), ())
        self.assertEqual(
            answer_dict(answer, Answer.YES, extra=[1]), {"language": "Lang", "unit": ".", "answer": "yes", "extra": [1]}
        )
        self.assertEqual(answer_dict(answer), {"language": "Lang", "unit": "."})


class UnknownsForTests(unittest.TestCase):
    def test_unknown_settings_count_for_what_is_read(self) -> None:
        settings = Unknown(origin=ORIGIN, subject="s", reason="not read", hides="settings", tools=("CMake",))
        commands = Unknown(origin=ORIGIN, subject="c", reason="not split")
        facts = Facts((settings, commands))
        self.assertEqual(unknowns_for((), facts), ("c: not split (ci.yml:jobs.test)",))
        self.assertEqual(len(unknowns_for((), facts, reads=("CMake",))), 2)
        self.assertEqual(len(unknowns_for((), facts, reads=("Meson",))), 1)

    def test_a_command_not_read_of_one_language_hides_none_of_another_s(self) -> None:
        """CodeQL's autobuild for C hides no Python command, nor where CI runs Python (platform-matrix)."""
        c_only = Facts((Unknown(origin=ORIGIN, subject="c", reason="not read", languages=frozenset({"C"})),))
        settings = Unknown(origin=ORIGIN, subject="s", reason="not read", hides="settings", tools=("CMake",))
        self.assertEqual(unread_commands(Facts((settings,))), ())
        said = ("c: not read (ci.yml:jobs.test)",)
        self.assertEqual(
            (unread_commands(c_only, language="Python"), unread_commands(c_only, language="C")), ((), said)
        )
        python, c = platform_answer("Python", c_only), platform_answer("C", c_only)
        self.assertEqual((python.unknowns if python else None, c.unknowns if c else None), ((), said))

    def test_where_ci_runs_a_language_is_by_its_ecosystem_or_toolchain(self) -> None:
        """A job without the language's ecosystem still runs it with its toolchain; one that sets up none is said."""
        python = frozenset({"Python"})
        jobs = (
            Job(origin=ORIGIN, job="a", name="a", os="linux", compilers=frozenset(), ecosystems=python),
            Job(
                origin=ORIGIN,
                job="b",
                name="b",
                os="macos",
                compilers=frozenset(),
                toolchains=frozenset({Toolchain(language="Python", version="3.13")}),
            ),
            Job(origin=ORIGIN, job="c", name="c", os="linux", compilers=frozenset()),
        )
        answer = platform_answer("Python", Facts(jobs))
        self.assertEqual(
            ([job.partition(":")[0] for job in answer.jobs], answer.unversioned) if answer else None,
            (["a", "b"], ("linux",)),
        )


def _never(_: Command, __: Facts) -> Run | None:
    return None


def _tool(
    name: str, languages: set[str], *granularities: Granularity, gates: Mapping[Granularity, str] | None = None
) -> Tool:
    return coverage_tool(
        name=name,
        languages=frozenset(languages),
        can={granularity: f"{name} --{granularity}" for granularity in granularities},
        measures=_never,
        gates=gates,
    )


def _measured(tool: str, *granularities: Granularity, scope: tuple[str, ...] = (".",)) -> ToolRun:
    return _run(tool, measured(*granularities), scope=scope)


def _run(tool: str, run: Run, scope: tuple[str, ...] = (".",)) -> ToolRun:
    return ToolRun(
        origin=ORIGIN, job="test", tool=tool, languages=frozenset({"Lang"}), provides=run.provides, scope=scope
    )


LINE, STATEMENT, BRANCH, PATH = Granularity.LINE, Granularity.STATEMENT, Granularity.BRANCH, Granularity.PATH
REPORT_HINT = "consider reporting branch coverage where it can be seen (a report CI publishes, a coverage service)"
GATE_HINT = "fail CI when branch coverage falls below a threshold (a Codecov status target)"
UNGATED = ", but no threshold fails CI when it falls"
TOOLS = (_tool("cov", {"Lang"}, LINE, BRANCH), _tool("paths", {"Lang"}, PATH), _tool("other", {"Other"}, BRANCH))


class CoverageRungTests(unittest.TestCase):
    """Three coverage rungs, each including those below: measured, reported (someone sees it), gated (CI fails)."""

    def test_the_rungs_are_levels_of_the_coverage_aspect(self) -> None:
        self.assertEqual(measured(LINE, BRANCH).provides, {COVERAGE: frozenset({"line", "branch"})})
        self.assertEqual(
            reported(LINE, BRANCH, gated=(BRANCH,)).provides,
            {COVERAGE: frozenset({"line", "branch", "line reported", "branch reported", "branch gated"})},
        )
        self.assertEqual(
            measured(LINE, reported=(BRANCH,)).provides,
            {COVERAGE: frozenset({"line", "branch", "branch reported"})},
        )
        self.assertEqual(measured(None, gated=(None,)).provides, {COVERAGE: frozenset()})

    def test_the_rung_a_run_reaches_for_a_granularity(self) -> None:
        levels = reported(LINE, gated=(BRANCH,)).provides[COVERAGE]
        self.assertEqual(rung_of(levels, LINE), Rung.REPORTED)
        self.assertEqual(rung_of(levels, BRANCH), Rung.GATED)
        self.assertIsNone(rung_of(levels, PATH))
        self.assertEqual(rung_of(measured(PATH).provides[COVERAGE], PATH), Rung.MEASURED)
        self.assertLess(Rung.MEASURED.rank, Rung.REPORTED.rank)
        self.assertLess(Rung.REPORTED.rank, Rung.GATED.rank)


class CoverageAnswerTests(unittest.TestCase):
    def test_the_answer_says_the_highest_rung_reached_and_the_tools_at_each(self) -> None:
        runs = (
            _run("cov", measured(BRANCH)),
            _run("report", reported(BRANCH)),
            _run("gate", reported(LINE, gated=(LINE,))),
        )
        answer = coverage_answer("Lang", Facts(runs), TOOLS)
        self.assertEqual((answer[BRANCH].rung, answer[BRANCH].tools), (Rung.REPORTED, ("cov", "report")))
        self.assertEqual((answer[BRANCH].reported, answer[BRANCH].gated), (("report",), ()))
        self.assertEqual(
            (answer[LINE].rung, answer[LINE].reported, answer[LINE].gated), (Rung.GATED, ("gate",), ("gate",))
        )
        self.assertEqual((answer[PATH].rung, answer[PATH].answer), (None, Answer.NO))
        as_dict = cast("dict[str, dict[str, object]]", answer.as_dict())
        self.assertEqual((as_dict["line"]["rung"], as_dict["path"]["rung"]), ("gated", None))

    def test_yes_no_and_impossible_by_what_the_known_tools_measure(self) -> None:
        answer = coverage_answer("Lang", Facts((_measured("cov", LINE),)), TOOLS)
        self.assertEqual(
            {granularity: found.answer for granularity, found in answer.granularities.items()},
            {
                LINE: Answer.YES,
                STATEMENT: Answer.IMPOSSIBLE,
                Granularity.REGION: Answer.IMPOSSIBLE,
                BRANCH: Answer.NO,
                PATH: Answer.NO,
            },
        )
        self.assertEqual(answer[LINE].tools, ("cov",))
        self.assertEqual(answer[BRANCH].known, ("cov --branch",))

    def test_what_could_not_be_read_makes_no_unknown(self) -> None:
        unread = Unknown(origin=ORIGIN, subject="the jobs", reason="a matrix computed by an expression")
        answer = coverage_answer("Lang", Facts((unread, _measured("cov", BRANCH))), TOOLS)
        self.assertEqual((answer[BRANCH].answer, answer[PATH].answer), (Answer.YES, Answer.UNKNOWN))
        unknowns = ["the jobs: a matrix computed by an expression (ci.yml:jobs.test)"]
        self.assertEqual((list(answer.unknowns), answer.as_dict()["unknowns"]), (unknowns, unknowns))

    def test_unread_settings_of_each_gating_tool_are_what_may_undo_it(self) -> None:
        """docs/rules.md section 1, rule 3: a setting not read may undo a threshold."""
        tools = (_tool("gate", {"Lang"}, LINE), _tool("second", {"Lang"}, LINE))
        gate, other = _run("gate", reported(LINE, gated=(LINE,))), _run("second", reported(LINE, gated=(LINE,)))
        unread = Unknown(origin=ORIGIN, subject="gate's file", reason="r", hides="settings", tools=("gate",))
        self.assertEqual(coverage_answer("Lang", Facts((gate,)), tools).unread_settings(), ())
        said = ("gate's file: r (ci.yml:jobs.test)",)
        self.assertEqual(coverage_answer("Lang", Facts((unread, gate)), tools).unread_settings(), said)
        # Another gating tool whose settings are all read keeps the threshold.
        self.assertEqual(coverage_answer("Lang", Facts((unread, gate, other)), tools).unread_settings(), ())
        # A run that gates nothing is no threshold to undo.
        reporting = _run("gate", reported(LINE))
        self.assertEqual(coverage_answer("Lang", Facts((unread, reporting)), tools).unread_settings(), ())
        # An unread command is no setting.
        command = replace(unread, hides="commands")
        self.assertEqual(coverage_answer("Lang", Facts((command, gate)), tools).unread_settings(), ())

    def test_a_threshold_only_after_merge_is_advised_and_a_run_without_one_is_a_run(self) -> None:
        """A run after merge that gates nothing would not count before merge either (upstream #739)."""
        late = "it runs only after merge (on: push)"
        runs = (
            replace(_run("gate", reported(BRANCH, gated=(LINE,))), advisory=late),
            replace(_run("gate", reported(LINE, gated=(LINE,))), advisory=late),
            replace(_run("report", reported(BRANCH)), advisory=late),
            replace(_run("failing", reported(BRANCH, gated=(BRANCH,))), advisory="continue-on-error"),
        )
        answer = coverage_answer("Lang", Facts(runs), TOOLS)
        self.assertEqual(answer.advised(), (("gate", late),))
        self.assertEqual((answer[BRANCH].rung, answer[BRANCH].tools), (Rung.REPORTED, ("report",)))
        self.assertEqual(answer[LINE].answer, Answer.NO)
        self.assertEqual(answer.as_dict()["advisory"], {"gate": late})

    def test_what_was_not_read_for_another_language_makes_no_unknown(self) -> None:
        other = Unknown(origin=ORIGIN, subject="the settings", reason="not read", languages=frozenset({"Other"}))
        answer = coverage_answer("Lang", Facts((other,)), TOOLS)
        self.assertEqual((answer[BRANCH].answer, answer.unknowns), (Answer.NO, ()))

    def test_a_tool_named_only_where_it_checks_nothing_is_said_unless_it_measures_elsewhere(self) -> None:
        inert = InertRun(origin=ORIGIN, job="test", tool="cov", languages=frozenset({"Lang"}), reason="--version")
        alone = coverage_answer("Lang", Facts((inert,)), TOOLS)
        self.assertEqual(
            (alone.inert_tools(), alone.as_dict()["inert"]), ((("cov", "--version"),), [["cov", "--version"]])
        )
        self.assertEqual(coverage_answer("Lang", Facts((inert, _measured("cov", LINE))), TOOLS).inert_tools(), ())

    def test_a_threshold_that_gates_nothing_is_said(self) -> None:
        low = replace(_run("cov", reported(BRANCH)), ungated="a floor of 0")
        answer = coverage_answer("Lang", Facts((low,)), TOOLS)
        self.assertEqual(
            (answer.ungated, answer.as_dict()["ungated"]), ((("cov", "a floor of 0"),), [["cov", "a floor of 0"]])
        )

    def test_answers_are_json_ready(self) -> None:
        found = coverage_answer("Lang", Facts((_measured("cov", BRANCH),)), TOOLS).as_dict()
        self.assertEqual(
            found["branch"],
            {
                "answer": "yes",
                "rung": "measured",
                "tools": ["cov"],
                "reported": [],
                "gated": [],
                "known": ["cov --branch"],
                "gates": {},
            },
        )
        self.assertEqual(found["language"], "Lang")
        self.assertFalse({"advisory", "inert", "ungated"} & set(found))
        gating = (_tool("cov", {"Lang"}, BRANCH, gates={BRANCH: "cov --min"}),)
        self.assertEqual(
            cast("dict[str, object]", coverage_answer("Lang", Facts(), gating).as_dict()["branch"])["gates"],
            {"cov": "cov --min"},
        )


class CoverageToolTests(unittest.TestCase):
    def test_it_says_how_to_measure_and_how_to_gate_each_granularity(self) -> None:
        tool = coverage_tool(
            name="cov",
            languages=frozenset({"Lang"}),
            can={LINE: "cov", BRANCH: "cov -b"},
            measures=_never,
            reads=("cov settings",),
            gates={BRANCH: "cov --min"},
        )
        levels = {"line": "cov", "branch": "cov -b", "branch gated": "cov --min"}
        expected = Tool(
            name="cov", languages=frozenset({"Lang"}), can={COVERAGE: levels}, claims=_never, reads=("cov settings",)
        )
        self.assertEqual(tool, expected)
        self.assertEqual(_tool("cov", {"Lang"}, LINE).can, {COVERAGE: {"line": "cov --line"}})


class CoveragePolicyTests(unittest.TestCase):
    def test_branch_coverage_is_required_or_else_the_finest_possible(self) -> None:
        self.assertEqual(required_coverage(coverage_answer("Lang", Facts(), TOOLS)), BRANCH)
        statements = (_tool("go", {"Lang"}, LINE, STATEMENT),)
        self.assertEqual(required_coverage(coverage_answer("Lang", Facts(), statements)), STATEMENT)

    def test_a_language_no_tool_measures_is_skipped(self) -> None:
        self.assertEqual(
            judge_coverage(coverage_answer("Zig", Facts(), TOOLS), allow_unknown=False),
            Result(status=Status.SKIP, message="no known tool measures the coverage of Zig"),
        )

    def test_the_message_says_the_rung_reached_and_suggests_the_next(self) -> None:
        cases = (
            (
                measured(BRANCH),
                Result.failed(
                    f"branch coverage is measured with cov{UNGATED}", REPORT_HINT, GATE_HINT, cause="report-only"
                ),
            ),
            (
                reported(BRANCH),
                Result.failed(f"branch coverage is reported with cov{UNGATED}", GATE_HINT, cause="report-only"),
            ),
            (
                reported(BRANCH, gated=(BRANCH,)),
                Result.passed("branch coverage is gated with cov", "consider adding path coverage (e.g. paths --path)"),
            ),
        )
        for run, expected in cases:
            with self.subTest(run=run):
                judged = judge_coverage(coverage_answer("Lang", Facts((_run("cov", run),)), TOOLS), allow_unknown=False)
                self.assertEqual(judged, expected)
        mixed = Facts((_run("cov", measured(BRANCH)), _run("gate", reported(BRANCH, gated=(BRANCH,)))))
        self.assertEqual(
            judge_coverage(coverage_answer("Lang", mixed, TOOLS), allow_unknown=False).message,
            "branch coverage is gated with gate",
        )

    def test_the_path_coverage_bonus_names_each_tool_measuring_it(self) -> None:
        both = Facts(
            (
                _run("cov", reported(BRANCH, gated=(BRANCH,))),
                _run("paths", measured(PATH)),
                _run("more", measured(PATH)),
            )
        )
        self.assertEqual(
            judge_coverage(coverage_answer("Lang", both, (*TOOLS, _tool("more", {"Lang"}, PATH))), allow_unknown=False),
            Result.passed(
                "branch coverage is gated with cov; path coverage bonus: measured with paths, more (not reported)"
            ),
        )

    def test_the_threshold_hint_names_how_the_tools_of_the_language_gate(self) -> None:
        """Upstream #741: the tools that measure it here, else every known one; a Codecov status target always."""
        tools = (
            _tool("cov", {"Lang"}, LINE, BRANCH, gates={LINE: "cov --min-lines", BRANCH: "cov --min-branches"}),
            _tool("gate", {"Lang"}, BRANCH, gates={BRANCH: "gate --min"}),
            _tool("plain", {"Lang"}, BRANCH),
            _tool("other", {"Other"}, BRANCH, gates={BRANCH: "other --min"}),
        )
        cases = {
            ("cov",): "cov --min-branches, ",
            ("plain",): "cov --min-branches, gate --min, ",
            ("plain", "gate"): "gate --min, ",
        }
        for ran, ways in cases.items():
            with self.subTest(ran=ran):
                facts = Facts(tuple(_run(tool, reported(BRANCH)) for tool in ran))
                expected = Result.failed(
                    f"branch coverage is reported with {', '.join(ran)}{UNGATED}",
                    f"fail CI when branch coverage falls below a threshold ({ways}a Codecov status target)",
                    cause="report-only",
                )
                self.assertEqual(judge_coverage(coverage_answer("Lang", facts, tools), allow_unknown=False), expected)
        lines = (_tool("cov", {"Lang"}, LINE, gates={LINE: "cov --min-lines"}),)
        judged = judge_coverage(
            coverage_answer("Lang", Facts((_run("cov", reported(LINE)),)), lines), allow_unknown=False
        )
        hint = "fail CI when line coverage falls below a threshold (cov --min-lines, a Codecov status target)"
        self.assertEqual(
            judged, Result.failed(f"line coverage is reported with cov{UNGATED}", hint, cause="report-only")
        )

    def test_an_answer_holds_the_ways_to_gate_each_granularity(self) -> None:
        tools = (
            _tool("cov", {"Lang"}, LINE, BRANCH, gates={LINE: "cov --min-lines", BRANCH: "cov --min-branches"}),
            _tool("gate", {"Lang"}, BRANCH, gates={BRANCH: "gate --min"}),
            _tool("other", {"Other"}, BRANCH, gates={BRANCH: "other --min"}),
        )
        both = (("cov", "cov --min-branches"), ("gate", "gate --min"))
        for facts in (Facts(), Facts((_run("gate", reported(BRANCH)),))):
            with self.subTest(runs=len(facts.all)):
                answer = coverage_answer("Lang", facts, tools)
                self.assertEqual(answer[BRANCH].gates, both)
                self.assertEqual(answer[LINE].gates, (("cov", "cov --min-lines"),))
                self.assertEqual(answer[PATH].gates, ())

    def test_the_path_coverage_bonus_says_its_rung(self) -> None:
        cases = (
            (measured(PATH), "path coverage bonus: measured with paths (not reported)"),
            (reported(PATH), "path coverage bonus: reported with paths"),
            (reported(PATH, gated=(PATH,)), "path coverage bonus: gated with paths"),
        )
        for run, bonus in cases:
            with self.subTest(run=run):
                facts = Facts((_run("cov", reported(BRANCH, gated=(BRANCH,))), _run("paths", run)))
                self.assertEqual(
                    judge_coverage(coverage_answer("Lang", facts, TOOLS), allow_unknown=False).message,
                    f"branch coverage is gated with cov; {bonus}",
                )

    def test_path_coverage_is_a_bonus(self) -> None:
        both = Facts((_run("cov", reported(BRANCH, gated=(BRANCH,))), _measured("paths", PATH)))
        self.assertEqual(
            judge_coverage(coverage_answer("Lang", both, TOOLS), allow_unknown=False).message,
            "branch coverage is gated with cov; path coverage bonus: measured with paths (not reported)",
        )


@contextmanager
def _known_tools(*tools: Tool) -> Iterator[None]:
    """The known tools replaced by `tools`, with caches derived from them cleared on entering and leaving."""
    forget()
    try:
        with (
            mock.patch("project_validator.questions.coverage.known_tools", return_value=tools),
            mock.patch("project_validator.facts.tools.known_tools", return_value=tools),
        ):
            yield
    finally:
        forget()


class LanguagesOfOneEcosystemTests(unittest.TestCase):
    def test_languages_judged_differently_are_labelled(self) -> None:
        c_only = coverage_tool(
            name="ccov", languages=frozenset({"C"}), can={BRANCH: "ccov"}, measures=lambda *_: measured(BRANCH)
        )
        cxx_lines = coverage_tool(
            name="xxcov", languages=frozenset({"C++"}), can={LINE: "xxcov"}, measures=lambda *_: measured(LINE)
        )
        files = {"main.c": "", "app.cpp": "", **github_job("ubuntu-latest", "ccov")}
        with _known_tools(c_only, cxx_lines), temp_project(files) as root:
            result = coverage.run(make_context(root))
        self.assertEqual(
            result.message,
            f"C: branch coverage is measured with ccov{UNGATED}; C++: line coverage is measured with xxcov{UNGATED}",
        )
        # A language no known tool handles is not judged by the check at all.
        with _known_tools(c_only), temp_project(files) as root:
            self.assertEqual(
                coverage.run(make_context(root)).message, f"C: branch coverage is measured with ccov{UNGATED}"
            )


class UnitTests(unittest.TestCase):
    def test_a_run_covers_its_directory_what_is_below_it_and_the_unit_it_is_in(self) -> None:
        units = (".", "packages/a", "packages/a/sub", "packages/b", "packages/ab")
        run = _measured("cov", BRANCH, scope=("packages/a",))
        # A workspace member is a unit of its own: a run in it does not cover the root unit above it.
        self.assertEqual([run.covers(unit, units) for unit in units], [False, True, True, False, False])
        self.assertTrue(_measured("cov", BRANCH).covers("packages/b", units))
        # A run in a directory of a unit (its `src/`) covers that unit.
        inside = _measured("cov", BRANCH, scope=("packages/a/src",))
        self.assertEqual([inside.covers(unit, units) for unit in units], [False, True, False, False, False])
        self.assertTrue(_measured("cov", BRANCH, scope=("src",)).covers(".", units))

    def test_many_units_and_runs_are_covered_quickly(self) -> None:
        """Each run's directory is placed among the units once, not once per unit asked (40 units and runs here)."""
        units = tuple(f"crates/member{number}" for number in range(40))
        runs = [_measured("cov", BRANCH, scope=(unit,)) for unit in units]
        covered: list[int] = []
        compared = calls(
            tools, "within", lambda: covered.append(sum(run.covers(unit, units) for run in runs for unit in units))
        )
        self.assertEqual(covered, [len(units)])
        # One comparison per (run, unit) asked plus one per unit to place each run: 2 x 40 x 40, not 40 x 40 x 40.
        self.assertLessEqual(compared, 2 * len(units) ** 2)

    def test_a_format_is_answered_in_the_units_whose_files_are_in_it(self) -> None:
        facts = Facts(
            (
                Unit(origin=Origin(path="."), build_systems=(), languages=frozenset(), formats=frozenset({"WDATA"})),
                Unit(origin=Origin(path="b"), build_systems=("npm",), languages=frozenset({"Lang"})),
            )
        )
        self.assertEqual((units_of("WDATA", facts), units_of("Lang", facts)), ((".",), ("b",)))
        self.assertEqual(units_of("WDATA", Facts()), (".",))

    def test_every_question_is_asked_of_the_languages_or_formats_it_is_about(self) -> None:
        with isolated_registry(), temp_project({"src/a.wdata": "", "setup.py": ""}) as root:
            register(FORMAT_ECOSYSTEM)
            found = answers(make_context(root))
        kinds = {question.name: question.kinds for question in known_questions()}
        self.assertEqual((kinds["coverage"], kinds["wellformed"]), (LANGUAGES, FORMATS))
        self.assertEqual(kinds["static-analysis"], LANGUAGES | FORMATS)
        for question, entries in found.items():
            with self.subTest(question=question):
                asked = [entry["language"] for entry in cast("list[dict[str, object]]", entries)]
                # A language is always listed; a format only where a tool could answer, and always for parsing.
                self.assertEqual("Python" in asked, "language" in kinds[question])
                self.assertLessEqual(set(asked) - {"Python"}, {"WDATA"} if "format" in kinds[question] else set())
                if question == "wellformed":
                    self.assertEqual(asked, ["WDATA"])

    def test_each_unit_of_a_language_is_answered(self) -> None:
        facts = Facts(
            (
                Unit(origin=Origin(path="a"), build_systems=("npm",), languages=frozenset({"Lang"})),
                Unit(origin=Origin(path="b"), build_systems=("npm",), languages=frozenset({"Lang"})),
                _measured("cov", BRANCH, scope=("a",)),
            )
        )
        answers = {unit: coverage_answer("Lang", facts, TOOLS, unit)[BRANCH].answer for unit in ("a", "b")}
        self.assertEqual(answers, {"a": Answer.YES, "b": Answer.NO})


class BoundModuleTests(unittest.TestCase):
    def test_the_native_modules_of_the_answer_s_language_its_unit_builds(self) -> None:
        def module(path: str, language: str) -> TestedThrough:
            return TestedThrough(origin=Origin(path=path), language=language, host="Python", module="m")

        mine, other_unit, other_language = (
            module("lib/src/m.rs", "Rust"),
            module("app/m.rs", "Rust"),
            module("lib/m.c", "C"),
        )
        facts = Facts([mine, other_unit, other_language])
        answer = ToolAnswer(aspect="tests", language="Rust", unit="lib", level="runs", answer=Answer.YES)
        self.assertEqual(_bound(answer, facts, ("lib", "app")), [mine])
