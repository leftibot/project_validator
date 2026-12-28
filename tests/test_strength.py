"""A tool's strength (upstream #295): disabled rules and suppressions weaken it; a gate needs half strength."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from dataclasses import replace
from unittest import mock

from project_validator.analysis import analyse
from project_validator.core import Status
from project_validator.facts import Facts, Origin
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.suppressions import (
    BLANKET,
    FILE,
    GLOBAL,
    KEY,
    STYLISTIC,
    Disabled,
    Suppression,
    Suppressions,
)
from project_validator.facts.testing import TestFile
from project_validator.plugins import discover
from project_validator.score import score, turned_down
from project_validator.strength import COVERED, DENSITY, TurnedOff, strengths, turned_off
from project_validator.test_idioms import TestCode
from tests.support import github_job, make_context, temp_project
from tests.test_score import place, report

PASS, WARN = Status.PASS, Status.WARN


def _disabled(kind: str, scope: str = GLOBAL, *, justified: bool = False, tool: str = "clang-tidy") -> Disabled:
    return Disabled(
        origin=Origin(path=".clang-tidy"), tool=tool, diagnostic="x", kind=kind, scope=scope, justified=justified
    )


def _source(lines: int, language: str = "C++") -> SourceFile:
    return SourceFile(origin=Origin(path=f"src/{lines}.cpp"), language=language, lines=lines)


def _strength(*facts: object, tool: str = "clang-tidy") -> float:
    return strengths(Facts(facts)).get(tool, 1.0)  # type: ignore[arg-type]  # the tests pass facts of any kind


def _cost(*facts: object) -> float:
    """What the facts take off clang-tidy's strength, in 1,000 lines of C++."""
    return 1.0 - _strength(_source(1000), *facts)


def _inline(path: str, *found: Suppression, blanket: bool = False) -> Suppressions:
    return Suppressions(origin=Origin(path=path), tool="clang-tidy", found=found, blanket=blanket)


def _finds_bugs(rule: str = "bugprone-x", *, justified: bool = False) -> Suppression:
    return Suppression(rules=(rule,), justified=justified, kind=KEY)


def _lint(rule: str = "readability-x") -> Suppression:
    return Suppression(rules=(rule,), kind=STYLISTIC)


def _spread(count: int, *, justified: bool = False, rule: str = "bugprone-x") -> list[Suppressions]:
    """`count` comments turning off `rule`, one per file."""
    return [_inline(f"src/{number}.cpp", _finds_bugs(rule, justified=justified)) for number in range(count)]


class StrengthTests(unittest.TestCase):
    def test_what_the_configuration_turns_off_weighs_by_kind_scope_and_reason(self) -> None:
        for disabled, expected in (
            (_disabled(KEY), 0.75),
            (_disabled(KEY, justified=True), 0.88),
            (_disabled(KEY, FILE), 0.95),
            (_disabled(KEY, FILE, justified=True), 0.98),
            (_disabled(STYLISTIC), 1.0),  # non-bug lint rules do not count
            (_disabled(STYLISTIC, justified=True), 1.0),
            (_disabled(STYLISTIC, FILE), 1.0),
            (_disabled(BLANKET), 0.0),
            (_disabled(BLANKET, FILE), 0.5),
        ):
            with self.subTest(disabled=disabled):
                self.assertAlmostEqual(_strength(disabled), expected)

    def test_weights_add_up_and_strength_is_never_below_nothing(self) -> None:
        self.assertAlmostEqual(_strength(_disabled(KEY), _disabled(KEY)), 0.5)
        self.assertEqual(_strength(*(_disabled(KEY) for _ in range(5))), 0.0)

    def test_comments_that_turn_off_rules_that_find_bugs_weigh_by_how_dense_they_are(self) -> None:
        self.assertAlmostEqual(_cost(*_spread(10, justified=True)), 0.05)
        python = SourceFile(origin=Origin(path="tool.py"), language="Python", lines=9000)
        only_its_languages = 1.0 - _strength(_source(1000), python, *_spread(10, justified=True))
        self.assertAlmostEqual(only_its_languages, 0.05)

    def test_the_density_is_per_thousand_lines_and_per_comment(self) -> None:
        self.assertAlmostEqual(1.0 - _strength(_source(2000), *_spread(10, justified=True)), 0.025)
        self.assertAlmostEqual(
            _cost(_inline("src/a.cpp", _finds_bugs(justified=True), _finds_bugs(justified=True))), 0.01
        )

    def test_the_density_counts_the_lines_of_every_role_but_test_data(self) -> None:
        """Suppressions are read in tests, tooling and examples too (#712): so are the lines they are spread over."""
        tests = SourceFile(origin=Origin(path="tests/a.cpp"), language="C++", lines=1000, role="test")
        fixture = SourceFile(origin=Origin(path="tests/fixtures/b.cpp"), language="C++", lines=8000, role="test")
        self.assertAlmostEqual(1.0 - _strength(_source(1000), tests, fixture, *_spread(10, justified=True)), 0.025)

    def test_comments_naming_no_rule_where_none_can_be_named_are_held_below_turning_everything_off(self) -> None:
        """`@ts-expect-error` names no rule (docs/rules.md section 7): it is held below a blanket, not a key rule."""
        source = _source(1000, "TypeScript")

        def comments(path: str) -> Suppressions:
            return Suppressions(origin=Origin(path=path), tool="tsc", found=(Suppression(justified=True),) * 200)

        self.assertAlmostEqual(1.0 - _strength(source, comments("a.ts"), tool="tsc"), 0.4)  # a file's blanket
        files = (comments(f"{name}.ts") for name in "abc")
        self.assertAlmostEqual(1.0 - _strength(source, *files, tool="tsc"), 0.5)  # all of them weigh at most half

    def test_a_tool_of_no_language_of_its_own_is_held_below_turning_the_rule_off(self) -> None:
        """The compiler has no product lines of its own to spread its comments over."""
        warning = Suppression(rules=("conversion",), justified=True)
        found = Suppressions(origin=Origin(path="src/a.cpp"), tool="compiler", found=(warning,))
        self.assertAlmostEqual(_strength(_source(1000), found, tool="compiler"), 1.0 - 0.8 * 0.02)

    def test_a_file_turned_off_whole_adds_to_the_comments(self) -> None:
        both = (_inline("src/a.cpp", _finds_bugs(justified=True)), _inline("src/b.cpp", blanket=True))
        self.assertAlmostEqual(_cost(*both), 0.505)

    def test_an_unsafe_block_clippy_makes_give_a_reason_weakens_the_compiler(self) -> None:
        files = {
            "Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n",
            **github_job("ubuntu-latest", "cargo clippy -- -D warnings"),
            "src/lib.rs": "#![deny(clippy::undocumented_unsafe_blocks)]\n"
            "fn f(p: *const u8) -> u8 {\n    unsafe { *p }\n}\n",
        }
        with temp_project(files) as root:
            self.assertEqual(strengths(make_context(root).facts), {"rustc": 0.984})

    def test_an_unprefixed_allow_weakens_rustc_not_clippy(self) -> None:
        """`#[allow(unused_must_use)]` with its reason silences rustc's lint, not clippy's (#898)."""
        files = {
            "Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n",
            **github_job("ubuntu-latest", "cargo clippy -- -D warnings"),
            "src/lib.rs": "// The result is logged.\n#[allow(unused_must_use)]\nfn f() {}\n",
        }
        with temp_project(files) as root:
            found = strengths(make_context(root).facts)
        self.assertEqual(sorted(found), ["rustc"])

    def test_a_comment_that_breaches_its_check_costs_no_strength(self) -> None:
        """It loses its file's lines instead (#932): one giving no reason, or naming no rule its syntax could name."""
        self.assertEqual(_cost(*_spread(5)), 0.0)
        self.assertEqual(_cost(_inline("src/a.cpp", Suppression(kind=KEY, justified=True))), 0.0)

    def test_comments_that_turn_off_lint_rules_that_find_no_bugs_are_free(self) -> None:
        self.assertEqual(_cost(_inline("src/a.cpp", *(_lint() for _ in range(50)))), 0.0)
        self.assertEqual(_cost(*(_inline(f"src/{number}.cpp", _lint()) for number in range(50))), 0.0)

    def test_one_comment_costs_less_than_many_and_many_less_than_turning_the_rule_off(self) -> None:
        one, many = _cost(*_spread(1, justified=True)), _cost(*_spread(200, justified=True))
        everywhere = _cost(_disabled(KEY, justified=True))
        self.assertLess(0.0, one)  # a reason costs less, never nothing
        self.assertLess(one, many)
        self.assertLess(many, everywhere)

    def test_comments_in_one_file_cost_less_than_turning_the_rule_off_for_that_file(self) -> None:
        comments = (_finds_bugs(justified=True) for _ in range(40))
        self.assertLess(_cost(_inline("src/a.cpp", *comments)), _cost(_disabled(KEY, FILE, justified=True)))

    def test_each_rule_is_held_below_turning_it_off_on_its_own(self) -> None:
        one_rule = _cost(*_spread(200, justified=True))
        self.assertAlmostEqual(
            _cost(*_spread(200, justified=True), *_spread(200, rule="bugprone-y", justified=True)), 2 * one_rule
        )
        many_rules = [
            comment for rule in range(10) for comment in _spread(200, rule=f"bugprone-{rule}", justified=True)
        ]
        self.assertAlmostEqual(_cost(*many_rules), 0.5)  # the comments weigh at most half together

    def test_a_comment_naming_several_rules_counts_for_each_that_finds_bugs(self) -> None:
        both = Suppression(rules=("bugprone-x", "bugprone-y", "readability-z"), kind=KEY, justified=True)
        self.assertAlmostEqual(_cost(_inline("src/a.cpp", both)), 0.01)

    def test_a_file_turned_off_whole_weighs_as_everything_off_for_one_file(self) -> None:
        self.assertAlmostEqual(_cost(_inline("src/a.cpp", blanket=True)), 0.5)

    def test_a_tool_nothing_turns_off_is_at_full_strength(self) -> None:
        self.assertNotIn("clang-tidy", strengths(Facts(())))

    def test_from_a_project(self) -> None:
        files = {"main.cpp": "int main() {}\n", ".clang-tidy": "Checks: 'bugprone-*,-bugprone-narrowing-conversions'\n"}
        with temp_project(files) as root:
            self.assertAlmostEqual(strengths(make_context(root).facts)["clang-tidy"], 0.75)


def _scored(strength: Mapping[str, float]) -> tuple[float, float, list[str]]:
    """The slot's filled share, its extra credit in slots, and its next steps."""
    found = score([report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))], strengths=strength)
    return found.filled / found.slots, found.extra_slots / found.slots, [step.check for step in found.next_steps]


class ScoreTests(unittest.TestCase):
    def test_a_gate_below_half_strength_warns_turned_down(self) -> None:
        """A passing place whose strongest tool is below `COVERED` warns, turned down (#931); at 0 it is absent."""
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy"), place(PASS, "ruff check", unit="b"))]
        [found] = turned_down(reports, {"clang-tidy": 0.4})
        weak, strong = found.result.places
        self.assertEqual((found.result.status, found.result.causes), (Status.WARN, ("turned-down",)))
        self.assertEqual((weak.result.status, weak.result.causes), (Status.WARN, ("turned-down",)))
        self.assertIn("its tools are turned off more than half (strength 0.40)", weak.result.message)
        self.assertIs(strong.result.status, PASS)
        [off] = turned_down(reports, {"clang-tidy": 0.0})
        self.assertEqual((off.result.places[0].result.status, off.result.status), (Status.FAIL, Status.FAIL))
        self.assertEqual(turned_down(reports, {"clang-tidy": COVERED}), tuple(reports))

    def test_an_analysis_warns_where_a_tool_is_turned_off_more_than_half(self) -> None:
        files = {
            "a.py": "x = 1\n",
            "pyproject.toml": "[tool.ruff.lint]\nignore = ['F', 'B', 'E', 'PL', 'S']\n",
            **github_job("ubuntu-latest", "ruff check ."),
        }
        with temp_project(files) as root:
            [found] = analyse(
                make_context(root), [check for check in discover().checks if check.name == "static-analysis"]
            ).reports
        self.assertEqual((found.result.status, found.result.causes), (WARN, ("turned-down",)))

    def test_a_gate_that_already_warns_keeps_its_own_cause_beside_a_turned_down_place(self) -> None:
        reports = [report("static-analysis", WARN, place(PASS, "clang-tidy"), place(WARN, "ruff check", unit="b"))]
        [found] = turned_down(reports, {"clang-tidy": 0.4})
        self.assertEqual((found.result.status, found.result.causes), (WARN, ("core-only",)))
        self.assertEqual([place.result.causes for place in found.result.places], [("turned-down",), ("core-only",)])

    def test_a_gate_below_half_strength_fills_by_its_strength_but_is_not_in_place(self) -> None:
        """Strength multiplies smoothly (#930); below `COVERED` it is not in place."""
        self.assertEqual(COVERED, 0.5)
        self.assertAlmostEqual(_scored({"clang-tidy": 0.4, "cppcheck": 0.3})[0], 0.4)
        self.assertEqual(_scored({"clang-tidy": 0.4, "cppcheck": 0.3})[2], ["static-analysis"])
        self.assertEqual(_scored({})[0], 1)

    def test_a_gate_turned_off_more_than_half_is_a_step_to_turn_it_back_on(self) -> None:
        found = score([report("static-analysis", PASS, place(PASS, "clang-tidy"))], strengths={"clang-tidy": 0.4})
        (step,) = found.next_steps
        self.assertEqual(step.message, "its tools are turned off more than half (strength 0.40)")
        self.assertTrue(step.hint.startswith("turn back on what their configuration and the code's suppressions"))

    def test_a_slot_is_filled_as_far_as_its_strongest_tool_is_strong(self) -> None:
        """A tool at 0.9 strength fills 0.9 of its slot."""
        self.assertAlmostEqual(_scored({"clang-tidy": 0.4, "cppcheck": 0.6})[0], 0.6)
        self.assertAlmostEqual(_scored({"clang-tidy": 0.99})[0], 1.0)  # cppcheck is still at full strength
        self.assertAlmostEqual(_scored({"clang-tidy": 0.9, "cppcheck": 0.75})[0], 0.9)
        self.assertEqual(_scored({"clang-tidy": 0.9, "cppcheck": 0.75})[2], [])  # still in place: not a next step

    def test_extra_credit_scales_with_the_tools_strength(self) -> None:
        full, half = _scored({})[1], _scored({"clang-tidy": 0.5, "cppcheck": 0.5})[1]
        self.assertAlmostEqual(half, full * 0.5)  # by their mean strength, once: not again by the slot's fill

    def test_the_cell_says_how_strong_its_tools_are(self) -> None:
        found = score([report("static-analysis", PASS, place(PASS, "clang-tidy"))], strengths={"clang-tidy": 0.75})
        # `as_dict()` gives JSON-shaped values, typed object.
        self.assertEqual(found.as_dict()["cells"][0]["strength"], 0.75)  # type: ignore[index]

    def test_a_place_with_no_tools_is_as_strong_as_it_is(self) -> None:
        found = score([report("license", PASS)], strengths={"clang-tidy": 0.0})
        self.assertEqual(found.filled, found.slots)


class ReenableTests(unittest.TestCase):
    """The best next step: re-enable a bug-finding diagnostic and fix what it finds."""

    def test_turned_off_lists_what_finds_bugs_heaviest_first(self) -> None:
        facts = Facts(
            (
                _disabled(STYLISTIC),
                Disabled(origin=Origin(path=".clang-tidy"), tool="clang-tidy", diagnostic="bugprone-a", kind=KEY),
                Disabled(origin=Origin(path="CMakeLists.txt"), tool="clang-tidy", diagnostic="*", kind=BLANKET),
            )
        )
        self.assertEqual(
            [(found.diagnostic, found.path, found.weight) for found in turned_off(facts)],
            [("*", "CMakeLists.txt", 1.0), ("bugprone-a", ".clang-tidy", 0.25)],
        )

    def test_re_enabling_a_diagnostic_is_a_step_worth_what_it_restores(self) -> None:
        off = TurnedOff(tool="clang-tidy", diagnostic="bugprone-a", path=".clang-tidy", weight=0.25)
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy")), report("tests-run", PASS, place(PASS))]
        blocked = score(reports, strengths={"clang-tidy": 0.4}, turned_off=(off,))
        [step] = [step for step in blocked.next_steps if step.message.startswith("re-enable")]
        self.assertEqual(step.message, "re-enable bugprone-a in .clang-tidy (clang-tidy)")
        self.assertEqual(step.hint, "re-enable bugprone-a in .clang-tidy and fix what clang-tidy finds")
        self.assertEqual(
            step.describe(),
            "static-analysis (C++): +12.5 points; re-enable bugprone-a in .clang-tidy and fix what clang-tidy finds",
        )
        # The slot refills from 0.4 to 0.65, with no cliff at `COVERED` (#930): 2 slots of 4 (see `PRIORITY`).
        self.assertAlmostEqual(step.points, 100 * 0.25 * 2 / 4)
        unblocked = score(reports, strengths={"clang-tidy": 0.75}, turned_off=(off,))
        [step] = [step for step in unblocked.next_steps if step.message.startswith("re-enable")]
        self.assertAlmostEqual(step.points, 100 * 0.25 * 2 / 4)  # a gate in place still gains what it restores

    def test_a_step_says_why_its_diagnostic_matters_where_it_is_known(self) -> None:
        why = "it guards against undefined behaviour: reads and writes out of bounds"
        off = TurnedOff(tool="clang-tidy", diagnostic="cppcoreguidelines-pro-bounds-x", path=".clang-tidy", weight=0.25)
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy"))]
        found = score(reports, strengths={"clang-tidy": 0.4}, turned_off=(replace(off, why=why),))
        [step] = [step for step in found.next_steps if step.message.startswith("re-enable")]
        self.assertEqual(
            step.hint,
            f"re-enable cppcoreguidelines-pro-bounds-x in .clang-tidy and fix what clang-tidy finds; {why}",
        )

    def test_turned_off_carries_why_its_diagnostic_matters(self) -> None:
        disabled = Disabled(
            origin=Origin(path=".clang-tidy"), tool="clang-tidy", diagnostic="hicpp-a", kind=KEY, why="it guards"
        )
        self.assertEqual([found.why for found in turned_off(Facts((disabled,)))], ["it guards"])

    def test_a_gain_too_small_to_show_is_no_step(self) -> None:
        """Restoring less than a tenth of a point is not a step (reports show tenths)."""
        off = TurnedOff(tool="clang-tidy", diagnostic="bugprone-a", path=".clang-tidy", weight=0.001)
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))]
        found = score(reports, strengths={"clang-tidy": 0.6}, turned_off=(off,))
        self.assertFalse([step for step in found.next_steps if step.message.startswith("re-enable")])

    def test_the_step_is_the_first_passing_slot_its_tool_reaches(self) -> None:
        off = TurnedOff(tool="clang-tidy", diagnostic="bugprone-a", path=".clang-tidy", weight=0.25)
        failing = place(Status.FAIL, "clang-tidy", unit="a")
        reports = [
            report("tests-run", PASS, place(PASS)),
            report("static-analysis", PASS, failing, place(PASS, "clang-tidy")),
        ]
        found = score(reports, strengths={"clang-tidy": 0.4}, turned_off=(off,))
        [step] = [step for step in found.next_steps if step.message.startswith("re-enable")]
        self.assertEqual(
            (step.check, step.unit, step.tier, step.status, step.hides),
            # At 0.4 its slot warns, turned down (#931).
            ("static-analysis", ".", "core", Status.WARN, ("check-static-analysis--cpp--root",)),
        )

    def test_restored_extra_credit_is_a_gain(self) -> None:
        """cppcheck keeps the slot filled; clang-tidy back at 0.85 raises the tools' mean strength, so extra credit."""
        off = TurnedOff(tool="clang-tidy", diagnostic="bugprone-a", path=".clang-tidy", weight=0.25)
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))]
        found = score(reports, strengths={"clang-tidy": 0.6}, turned_off=(off,))
        [step] = [step for step in found.next_steps if step.message.startswith("re-enable")]
        self.assertAlmostEqual(step.points, 100 * 0.25 * 0.25 / 2)  # a quarter slot, by a quarter of the mean
        with mock.patch("project_validator.score.SMALLEST_STEP", step.points):
            again = score(reports, strengths={"clang-tidy": 0.6}, turned_off=(off,))
        self.assertIn(step, again.next_steps)  # a gain of just the smallest step is shown

    def test_it_restores_its_own_tool_alone(self) -> None:
        off = TurnedOff(tool="clang-tidy", diagnostic="bugprone-a", path=".clang-tidy", weight=0.15)
        reports = [report("static-analysis", PASS, place(PASS, "clang-tidy", "cppcheck"))]
        found = score(reports, strengths={"clang-tidy": 0.3, "cppcheck": 0.4}, turned_off=(off,))
        [step] = [step for step in found.next_steps if step.message.startswith("re-enable")]
        self.assertAlmostEqual(step.points, 100 * 0.05)  # clang-tidy back to 0.45 tops cppcheck's 0.4 by 0.05

    def test_from_a_project(self) -> None:
        files = {"main.cpp": "int main() {}\n", ".clang-tidy": "Checks: 'bugprone-*,-bugprone-narrowing-conversions'\n"}
        with temp_project(files) as root:
            [found] = turned_off(make_context(root).facts)
        self.assertEqual(
            (found.tool, found.diagnostic, found.path), ("clang-tidy", "bugprone-narrowing-conversions", ".clang-tidy")
        )


_PYTHON_FILES = {
    "pyproject.toml": "[project]\nname = 'app'\n",
    "app/__init__.py": "x = 1\n",
    "tests/test_app.py": "def test_x():\n    assert 1\n",
    "test_root.py": "def test_y():\n    assert 1\n",
}


def _python(files: Mapping[str, str]) -> tuple[float, list[str]]:
    """ruff's strength, and what it turns off that the next steps would re-enable."""
    with temp_project({**_PYTHON_FILES, **files}) as root:
        facts = make_context(root).facts
    return strengths(facts).get("ruff check", 1.0), [off.diagnostic for off in turned_off(facts)]


def _ruff_per_file(entries: str) -> dict[str, str]:
    return {"ruff.toml": f"[lint.per-file-ignores]\n{entries}"}


class TestIdiomTests(unittest.TestCase):
    """Rules `policy/test_idioms.toml` lists as wrong for test code cost nothing turned off only for tests (#558)."""

    def test_listed_rules_turned_off_for_test_paths_cost_nothing(self) -> None:
        """From the httpx trial: `"tests/**" = ["S101"]` cost static-analysis strength."""
        for glob in ("tests/*", "tests/**", "**/tests/**", "test_*.py"):
            with self.subTest(glob=glob):
                self.assertEqual(_python(_ruff_per_file(f'"{glob}" = ["S101", "S105", "S106", "S311"]\n')), (1.0, []))

    def test_flake8s_per_file_ignores_too(self) -> None:
        files = {".flake8": "[flake8]\nper-file-ignores =\n    tests/*: S101,S105\n    test_*.py: S101\n"}
        with temp_project({**_PYTHON_FILES, **files}) as root:
            facts = make_context(root).facts
        self.assertNotIn("flake8", strengths(facts))
        self.assertEqual(turned_off(facts), ())

    def test_in_a_mixed_entry_only_the_unlisted_rules_count(self) -> None:
        self.assertEqual(_python(_ruff_per_file('"tests/*" = ["S101", "B008"]\n')), (0.95, ["B008"]))

    def test_the_same_rules_turned_off_for_product_code_count(self) -> None:
        """Turned off, though breaching (no reason): their files' lines are lost instead of strength (#932). A
        negated glob covers no file seen, so it weighs."""
        for glob, strength in (("app/*", 1.0), ("*", 1.0), ("*.py", 1.0), ("!tests/*", 0.95)):
            with self.subTest(glob=glob):
                self.assertEqual(_python(_ruff_per_file(f'"{glob}" = ["S101"]\n')), (strength, ["S101"]))

    def test_an_unlisted_rule_turned_off_for_tests_alone_weighs_without_a_reason(self) -> None:
        """It covers no product file, so it breaches nothing: the tool's strength pays instead (#876)."""
        self.assertEqual(_python(_ruff_per_file('"tests/*" = ["B006"]\n')), (0.95, ["B006"]))

    def test_listed_rules_turned_off_everywhere_count(self) -> None:
        self.assertEqual(_python({"ruff.toml": '[lint]\nignore = ["S101"]\n'}), (0.75, ["S101"]))

    def test_a_comment_in_a_test_file_turning_off_only_listed_rules_costs_nothing(self) -> None:
        """`test_root.py` is a test by its name, though not in a test folder."""
        found = _strength(*self._inline("test_root.py", ("S101",), ("S101", "B008")), tool="ruff check")
        self.assertAlmostEqual(found, 1.0 - DENSITY)  # B008 alone

    def test_the_same_comment_in_product_code_counts(self) -> None:
        found = _strength(*self._inline("app/__init__.py", ("S101",)), tool="ruff check")
        self.assertAlmostEqual(found, 1.0 - DENSITY)

    def test_a_rule_is_off_only_for_tests_when_every_file_of_the_tools_languages_it_covers_is_a_test(self) -> None:
        """A test by its role or by its unit's role; files of other languages do not count; only a glob names files
        by name, and only a per-file switch-off is one for tests."""
        code = TestCode(
            Facts(
                (
                    Unit(origin=Origin(path="e2e"), build_systems=(), languages=frozenset(), role="test"),
                    SourceFile(origin=Origin(path="app/a.py"), language="Python"),
                    SourceFile(origin=Origin(path="app/a_check.py"), language="Python", role="test"),
                    SourceFile(origin=Origin(path="app/a_native.c"), language="C"),
                    SourceFile(origin=Origin(path="e2e/b.py"), language="Python"),
                )
            )
        )
        off = Disabled(origin=Origin(path="ruff.toml"), tool="ruff check", diagnostic="S101", kind=KEY, scope=FILE)
        for glob, free in (("a_check.py", True), ("app/a_*", True), ("e2e/*", True), ("app/*", False)):
            with self.subTest(glob=glob):
                self.assertEqual(code.free(replace(off, glob=glob)), free)
        self.assertFalse(code.free(replace(off, glob="e2e/*", scope=GLOBAL)))

    @staticmethod
    def _inline(path: str, *rules: tuple[str, ...]) -> tuple[object, ...]:
        found = tuple(
            Suppression(rules=named, kind=KEY, line=line, justified=True) for line, named in enumerate(rules, 1)
        )
        return (
            SourceFile(origin=Origin(path="app/__init__.py"), language="Python", lines=990),
            SourceFile(origin=Origin(path="test_root.py"), language="Python", lines=10),
            TestFile(origin=Origin(path="test_root.py"), language="Python", kind="pytest"),
            Suppressions(origin=Origin(path=path), tool="ruff check", found=found),
        )


_JAVASCRIPT_FILES = {
    "package.json": '{"name": "app", "devDependencies": {"eslint": "9"}}\n',
    "src/app.js": "export const x = 1;\n",
    "test/app.test.js": "expect(x).to.be.true;\n",
}


def _eslint(files: Mapping[str, str]) -> tuple[float, list[str]]:
    """ESLint's strength, and what it turns off that the next steps would re-enable."""
    with temp_project({**_JAVASCRIPT_FILES, **files}) as root:
        facts = make_context(root).facts
    return strengths(facts).get("eslint", 1.0), [off.diagnostic for off in turned_off(facts)]


class EslintPathSwitchOffTests(unittest.TestCase):
    """Rules an ESLint `overrides` entry or flat-config `files` object switches off are path switch-offs (docs/rules.md
    section 7). Without a reason they breach static-analysis, costing their files' lines rather than strength."""

    def test_a_flat_config_object_switching_off_a_bug_finding_rule_for_product_paths_counts(self) -> None:
        config = 'export default [\n  { files: ["src/**/*.js"], rules: { "no-undef": "off", eqeqeq: "error" } },\n];\n'
        self.assertEqual(_eslint({"eslint.config.js": config}), (1.0, ["no-undef"]))

    def test_an_eslintrc_override_counts_too(self) -> None:
        config = '{"overrides": [{"files": ["src/*.js"], "rules": {"no-undef": 0}}]}\n'
        for name in (".eslintrc.json", ".eslintrc"):
            with self.subTest(name):
                self.assertEqual(_eslint({name: config}), (1.0, ["no-undef"]))
        yaml = "overrides:\n  - files: [src/*.js]\n    rules:\n      no-undef: off\n"
        self.assertEqual(_eslint({".eslintrc.yml": yaml}), (1.0, ["no-undef"]))

    def test_a_reason_beside_the_entry_lowers_its_weight(self) -> None:
        config = (
            "module.exports = {\n  overrides: [{\n    files: ['src/*.js'],\n"
            "    // globals come from the page's script tags\n    rules: { 'no-undef': ['off'] },\n  }],\n};\n"
        )
        self.assertEqual(_eslint({".eslintrc.js": config}), (0.98, ["no-undef"]))

    def test_a_test_idiom_switched_off_for_tests_costs_nothing(self) -> None:
        """chai's `expect(x).to.be.true` trips no-unused-expressions."""
        config = 'export default [{ files: ["test/**"], rules: { "no-unused-expressions": "off" } }];\n'
        self.assertEqual(_eslint({"eslint.config.mjs": config}), (1.0, []))

    def test_rules_left_on_are_not_switched_off(self) -> None:
        config = 'export default [{ files: ["src/**"], rules: { "no-eval": 2, "no-undef": ["warn"] } }];\n'
        self.assertEqual(_eslint({"eslint.config.js": config}), (1.0, []))

    def test_a_yaml_eslintrc_without_extension_and_array_severities_count(self) -> None:
        """An extensionless `.eslintrc` may be YAML; `["off", {...}]` is off; a non-object entry is skipped."""
        config = "overrides:\n  - src/*.js\n  - files: src/*.js\n    rules:\n      no-undef: [off, {}]\n"
        self.assertEqual(_eslint({".eslintrc": config}), (1.0, ["no-undef"]))

    def test_escaped_quotes_and_rules_held_in_a_variable_in_a_script_config(self) -> None:
        """An escaped quote does not end a string; `rules` naming a variable is not read."""
        config = (
            "const shared = { 'no-undef': 'off' };\nexport default [\n"
            "  { files: ['src/it\\'s/*.js'], rules: { 'no-undef': 'off' } },\n"
            "  { files: ['lib/*.js'], rules: shared },\n];\n"
        )
        # It covers no file, so it breaches nothing and weighs.
        self.assertEqual(_eslint({"eslint.config.js": config}), (0.95, ["no-undef"]))

    def test_an_eslintrc_that_does_not_parse_switches_nothing_off(self) -> None:
        self.assertEqual(_eslint({".eslintrc.json": '{"overrides": [\n'}), (1.0, []))


class EslintGlobalSwitchOffTests(unittest.TestCase):
    """Rules switched off everywhere, at an eslintrc's top or in a flat config object without `files`, are global
    switch-offs priced in ESLint's strength (docs/rules.md section 7; found in 0c3b637f)."""

    def test_a_flat_config_object_without_files_switches_off_everywhere(self) -> None:
        config = 'export default [\n  { rules: { "no-undef": "off", eqeqeq: "error" } },\n];\n'
        self.assertEqual(_eslint({"eslint.config.js": config}), (0.75, ["no-undef"]))

    def test_an_eslintrc_s_top_level_rules_switch_off_everywhere(self) -> None:
        for name, config in (
            (".eslintrc.json", '{"rules": {"no-undef": 0}}\n'),
            (".eslintrc.yml", "rules:\n  no-undef: off\n"),
            (".eslintrc.js", "module.exports = { rules: { 'no-undef': ['off'] } };\n"),
            ("package.json", '{"name": "app", "eslintConfig": {"rules": {"no-undef": "off"}}}\n'),
        ):
            with self.subTest(name):
                self.assertEqual(_eslint({name: config}), (0.75, ["no-undef"]))

    def test_rules_left_on_everywhere_are_not_switched_off(self) -> None:
        config = 'export default [{ rules: { "no-eval": 2, "no-undef": ["warn"] } }];\n'
        self.assertEqual(_eslint({"eslint.config.js": config}), (1.0, []))


class ClangTidySubfolderTests(unittest.TestCase):
    """A `.clang-tidy` in a subfolder turns checks off for that folder's files only (docs/rules.md section 7)."""

    @staticmethod
    def _clang_tidy(files: Mapping[str, str]) -> float:
        base = {"src/main.cpp": "int main() {}\n", ".clang-tidy": "Checks: 'bugprone-*'\n"}
        with temp_project({**base, **files}) as root:
            return strengths(make_context(root).facts).get("clang-tidy", 1.0)

    def test_a_subfolder_s_switch_off_without_a_reason_breaches_rather_than_weighs(self) -> None:
        """It costs its files' lines in static-analysis instead (#932, #876)."""
        self.assertEqual(self._clang_tidy({"src/.clang-tidy": "Checks: '-bugprone-narrowing-conversions'\n"}), 1.0)

    def test_a_reason_beside_it_lowers_its_weight(self) -> None:
        """CLI11's src/.clang-tidy."""
        config = (
            "InheritParentConfig: true\n# the _inl.hpp definitions are compiled once here\n"
            'Checks: "-bugprone-narrowing-conversions"\n'
        )
        self.assertEqual(self._clang_tidy({"src/.clang-tidy": config}), 0.98)

    def test_switching_everything_off_there_puts_it_out_of_reach_rather_than_weighing(self) -> None:
        """Its files are missed instead (#962)."""
        self.assertEqual(self._clang_tidy({"src/.clang-tidy": "Checks: '-*'\n"}), 1.0)

    def test_the_top_level_one_is_global(self) -> None:
        self.assertEqual(
            self._clang_tidy({".clang-tidy": "Checks: 'bugprone-*,-bugprone-narrowing-conversions'\n"}), 0.75
        )


if __name__ == "__main__":
    unittest.main()
