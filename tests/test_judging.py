"""Judging: how results are built, settled before a policy judges, and combined across what was judged."""

from __future__ import annotations

import unittest
from collections.abc import Callable, Mapping
from dataclasses import replace
from types import MappingProxyType

from project_validator.checks.coverage import coverage
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Check, Detail, Options, Placed, Result, Status, worst
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.facts import Facts, Origin, Unknown
from project_validator.facts.analysis import ANALYSIS, CHECKS
from project_validator.facts.auxiliary import auxiliary_label, place_name
from project_validator.facts.coverage import Granularity
from project_validator.facts.exit_status import AFTER_MERGE, ON_LABEL
from project_validator.facts.structure import Unit
from project_validator.facts.tools import CORRECTS, UNMAINTAINED, Tool, handling
from project_validator.judging import (
    FLOOR,
    answered_check,
    auxiliary_unit_roles,
    by_ecosystem,
    combined,
    judged,
    labelled,
    not_enforced,
)
from project_validator.judging import _label as judging_label
from project_validator.policy import lifted, skipped_or_unknown, unknown
from project_validator.questions import Answer, LanguageAnswers
from project_validator.questions.coverage import CoverageAnswer, GranularityAnswer
from project_validator.questions.tooling import KnownTool, Ran, ToolAnswer, aspect_answers, extended, tool_answer
from project_validator.runner import run_check
from tests.support import Advised, checks_named, ci, make_context, temp_project


class ResultTests(unittest.TestCase):
    def test_skipped_is_a_result_like_the_others(self) -> None:
        self.assertEqual(
            Result.skipped("no known tool formats Zig", "why"),
            Result(status=Status.SKIP, message="no known tool formats Zig", details=("why",)),
        )

    def test_statuses_are_ordered_by_severity_a_fail_above_an_unknown(self) -> None:
        statuses = (Status.UNKNOWN, Status.SKIP, Status.WARN, Status.PASS, Status.FAIL)
        self.assertEqual(
            sorted(statuses, key=lambda status: status.severity),
            [Status.SKIP, Status.PASS, Status.WARN, Status.UNKNOWN, Status.FAIL],
        )

    def test_a_message_its_places_label_already_is_not_labelled_again(self) -> None:
        """An ecosystem whose places carry its label (`CMake (tests only)`) is not prefixed twice (#714)."""
        message = "CMake: cmakelint runs; CMake (tests only): cmakelint runs, but on none of this code"
        inner = Result(status=Status.FAIL, message=message, details=("CMake (tests only): lint test/",))
        folded = labelled({"CMake": inner, "C++": Result.passed("clang-tidy runs", "a detail")})
        self.assertEqual(
            (folded.message, folded.details),
            (f"{message}; C++: clang-tidy runs", ("CMake (tests only): lint test/", "C++: a detail")),
        )

    def test_a_text_several_subjects_give_is_named_once_with_all_of_them(self) -> None:
        """EnergyPlus's committed binaries (#786): each named once, with every language it concerns."""
        hint = "remove them from version control"
        c = Result.failed("2 build outputs are committed", "bin/a.exe", "bin/b.dylib", hint)
        fortran = Result.failed("1 build output is committed", "bin/a.exe", hint)
        folded = labelled({"C": c, "C++": c, "Fortran": fortran})
        self.assertEqual(
            folded.message, "C and C++: 2 build outputs are committed; Fortran: 1 build output is committed"
        )
        self.assertEqual(
            folded.details, ("C, C++ and Fortran: bin/a.exe", "C and C++: bin/b.dylib", f"C, C++ and Fortran: {hint}")
        )

    def test_a_message_naming_one_of_the_labels_names_is_not_labelled_again(self) -> None:
        """#738: under `Elixir and Erlang`, a message its languages label already keeps its own labels."""
        inner = "Elixir and Elixir (tests only): mix format runs; Erlang, Erlang (tests only): erlfmt runs"
        folded = labelled({"Elixir and Erlang": Result.passed(inner), "Shell": Result.passed("shfmt runs")})
        self.assertEqual(folded.message, f"{inner}; Shell: shfmt runs")
        listed = "Erlang, Erlang (tests only): erlfmt runs"
        self.assertEqual(labelled({"Elixir and Erlang": Result.passed(listed)}).message, listed)

    def test_a_text_a_subject_gives_in_and_out_of_its_auxiliary_code_names_it_once(self) -> None:
        """#786: an item is `Elixir`'s, never `Elixir and Elixir (tests only)`'s; a message holds for each."""
        hint = "remove them from version control"
        product = Result.failed("1 build output is committed", "bin/a.beam", hint)
        tests = Result.failed("1 build output is committed", "test/b.beam", hint)
        folded = labelled({"Elixir": product, "Elixir (tests only)": tests})
        self.assertIn(f"Elixir: {hint}", folded.details)
        # The message holds for each.
        self.assertEqual(folded.message, "Elixir and Elixir (tests only): 1 build output is committed")

    def test_one_text_at_two_places_is_two_items(self) -> None:
        """#786: an item is its text at its place; the same text about another file is another item."""
        c = Result.failed("1 file", Detail("no -Werror", file="a/CMakeLists.txt", line=3))
        cpp = Result.failed("1 file", Detail("no -Werror", file="b/meson.build", line=9))
        details = labelled({"C": c, "C++": cpp}).details
        places = [(d.file, d.line) for d in details if isinstance(d, Detail)]
        self.assertEqual(places, [("a/CMakeLists.txt", 3), ("b/meson.build", 9)])
        self.assertEqual(details, ("C: no -Werror", "C++: no -Werror"))
        same = labelled({"C": c, "C++": c}).details
        self.assertEqual(same, ("C and C++: no -Werror",))
        self.assertEqual([d.file for d in same if isinstance(d, Detail)], ["a/CMakeLists.txt"])

    def test_the_worst_status_is_the_most_severe_skip_for_none(self) -> None:
        self.assertEqual(worst((Status.PASS, Status.UNKNOWN, Status.WARN)), Status.UNKNOWN)
        self.assertEqual(worst((Status.UNKNOWN, Status.FAIL, Status.PASS)), Status.FAIL)
        self.assertEqual(worst(()), Status.SKIP)

    def test_a_place_is_named_as_its_caller_shows_the_unit(self) -> None:
        """#914: one builder for the score's, the views', the grid's and judging's labels."""
        for name, unit, auxiliary, said in (
            ("C++", "", (), "C++"),
            ("C++", "lib", (), "C++ in lib"),
            ("C++", ".", (), "C++ in the root"),
            ("", "tools", (), "tools"),
            ("", ".", (), "the root"),
            ("Python", "", ("only in tests code",), "Python (tests only)"),
            ("Python", "py", ("tooling",), "Python in py (auxiliary: tooling)"),
            ("", "", (), ""),
        ):
            with self.subTest(name=name, unit=unit, auxiliary=auxiliary):
                self.assertEqual(place_name(name, unit, auxiliary), said)
        self.assertEqual(place_name("C++"), "C++")

    def test_a_result_s_label_names_what_tells_its_places_apart(self) -> None:
        """One unit: the language; one language: the unit; else both (#914)."""
        for place, places, said in (
            (("C++", ".", ()), (("C++", ".", ()),), "C++"),
            (("C++", ".", ()), (("C++", ".", ()), ("Python", ".", ())), "C++"),
            (("C++", "lib", ()), (("C++", ".", ()), ("C++", "lib", ())), "lib"),
            (("C++", "lib", ()), (("C++", ".", ()), ("Python", "lib", ())), "C++ in lib"),
        ):
            with self.subTest(place=place, places=places):
                self.assertEqual(judging_label(place, places), said)
        tests = ("Python", ".", ("only in tests code",))
        self.assertEqual(judging_label(tests, (tests,)), "Python (tests only)")

    def test_folding_keeps_each_language_s_lines(self) -> None:
        """Upstream #877: a FAIL that reaches part of its code keeps that part when folded beside another language."""
        partly = Result(status=Status.FAIL, message="", share=0.6, floor=0.6)
        late = Result(status=Status.WARN, message="", causes=("after-merge",))
        self.assertAlmostEqual(labelled({"C": partly, "Objective-C": late}).fill, (0.6 + 0.5) / 2)
        # Weighed by each language's lines: 300 of C, 100 of Objective-C.
        folded = labelled({"C": partly, "Objective-C": late}, {"C": 300, "Objective-C": 100})
        self.assertIs(folded.status, Status.FAIL)
        self.assertAlmostEqual(folded.fill, 0.75 * 0.6 + 0.25 * 0.5)
        # Folded warnings keep what holds them below the bar.
        gated = Result(status=Status.WARN, message="", floor=0.5, causes=("after-merge",))
        warned = labelled({"C": gated, "Objective-C": Result.passed("")}, {"C": 100, "Objective-C": 100})
        self.assertEqual(warned.histogram, (((), 0.75), (("after-merge",), 0.25)))

    def test_folding_keeps_each_language_s_lines_by_cause(self) -> None:
        """#937: the folded lines are each language's, weighed by its lines, under their own causes."""
        lines = (((), 0.5), (("after-merge",), 0.25), (("absent",), 0.25))
        partly = Result(status=Status.FAIL, message="", lines=lines)
        late = Result(status=Status.WARN, message="", causes=("core-only",))
        folded = labelled({"C": partly, "Objective-C": late}, {"C": 300, "Objective-C": 100})
        self.assertIs(folded.status, Status.FAIL)
        self.assertEqual(
            folded.histogram, (((), 0.375), (("after-merge",), 0.1875), (("absent",), 0.1875), (("core-only",), 0.25))
        )
        warned = labelled({"C": late, "Objective-C": Result.passed("")})
        self.assertEqual(warned.histogram, ((("core-only",), 0.5), ((), 0.5)))

    def test_each_language_weighs_at_least_the_floor(self) -> None:
        """#959: a language with no product lines (a tool's settings file) keeps lines of its own, at least `FLOOR`
        of the place before the shares add up, as the score weighs sizes."""
        for failed in (Result.failed("not checked"), Result(status=Status.WARN, message="", causes=("after-merge",))):
            with self.subTest(status=failed.status):
                folded = labelled({"TOML": failed, "YAML": Result.passed("")}, {"TOML": 0, "YAML": 5})
                self.assertIs(folded.status, failed.status)
                self.assertAlmostEqual(dict(folded.histogram)[()], 1 / (1 + FLOOR))
        # Above the floor, the lines decide.
        folded = labelled({"C": Result.failed(""), "C++": Result.passed("")}, {"C": 30, "C++": 70})
        self.assertAlmostEqual(folded.fill, 0.7)

    def test_a_fail_beside_an_unknown_folds_to_fail(self) -> None:
        folded = labelled({"C": Result(status=Status.UNKNOWN, message="not read"), "C++": Result.failed("no gate")})
        self.assertIs(folded.status, Status.FAIL)


class SkippedOrUnknownTests(unittest.TestCase):
    def _settled(self, answer: Answer, *, allow_unknown: bool = False) -> Result | None:
        return skipped_or_unknown(
            answer,
            ("ci.yml: not read",),
            impossible="no known tool formats Zig",
            asks="whether CI enforces the formatting",
            hint="consider zig fmt --check",
            allow_unknown=allow_unknown,
        )

    def test_an_impossible_answer_is_skipped(self) -> None:
        self.assertEqual(self._settled(Answer.IMPOSSIBLE), Result.skipped("no known tool formats Zig"))

    def test_an_unknown_answer_is_an_error_unless_allowed(self) -> None:
        settled = self._settled(Answer.UNKNOWN)
        self.assertEqual(
            settled, unknown("whether CI enforces the formatting", ("ci.yml: not read",), "consider zig fmt --check")
        )
        self.assertEqual(settled.status if settled else None, Status.UNKNOWN)
        self.assertIsNone(self._settled(Answer.UNKNOWN, allow_unknown=True))

    def test_unread_reusable_workflows_and_actions_are_checked_first(self) -> None:
        check = "check the reusable workflows and actions CI uses, which may already do this"
        for found, checked in (
            ("reusable workflow org/repo/.github/workflows/ci.yml@v1 is not read", True),
            ("action.yml is not read: org/action@v1", True),
            ("ci.yml: not read", False),
        ):
            with self.subTest(found=found):
                self.assertEqual(check in unknown("m", (found,)).details, checked)

    def test_yes_and_no_are_left_to_the_policy(self) -> None:
        self.assertIsNone(self._settled(Answer.YES))
        self.assertIsNone(self._settled(Answer.NO))


class UnknownRuleTests(unittest.TestCase):
    """docs/rules.md section 1: what is not read lifts a shortfall it could make good (rule 2) and lowers a result
    resting on a setting it may undo (rule 3), each keeping what was found as its floor."""

    FOUND = Result(status=Status.WARN, message="m", details=("d",), share=0.5, causes=("core-only",))

    def test_a_shortfall_what_is_not_read_could_make_good_is_unknown_with_its_fill_as_floor(self) -> None:
        found = lifted(self.FOUND, ("ci.yml: not read",), "whether it holds", allow_unknown=False)
        expected = unknown("whether it holds", ("ci.yml: not read",), "d")
        self.assertEqual((found.message, found.details), (expected.message, expected.details))
        self.assertEqual((found.floor, found.share), (self.FOUND.fill, 0.5))
        # Its notes are kept (#686).
        noted = lifted(self.FOUND.noted("n"), ("ci.yml: not read",), "whether it holds", allow_unknown=False)
        self.assertEqual(noted.notes, ("n",))

    def _unsettled(self, given: Result) -> Result:
        """`given`, judged where a setting of clang-format's is in a file not read."""
        answer = replace(_answer("C", ".", "clang-format"), unsettled=("x.cmake: not read",))
        with temp_project({"a.c": ""}) as root:
            return judged(
                frozenset({"C"}),
                make_context(root),
                lambda language, _facts: LanguageAnswers(language=language, units=(answer,)),
                lambda _answer, *, allow_unknown=False: given,
                "formatting",
            )

    def test_nothing_unread_a_pass_or_unknowns_allowed_leave_it_as_it_is(self) -> None:
        passed = replace(self.FOUND, status=Status.PASS)
        for result, unread, allowed in ((self.FOUND, (), False), (passed, ("u",), False), (self.FOUND, ("u",), True)):
            with self.subTest(status=result.status, unread=unread, allowed=allowed):
                self.assertIs(lifted(result, unread, "a", allow_unknown=allowed), result)

    def test_a_result_resting_on_a_setting_not_read_is_unknown_keeping_its_details_and_share(self) -> None:
        found = self._unsettled(self.FOUND)
        expected = unknown("m, but whether its settings leave it in effect", ("x.cmake: not read",), "d")
        self.assertEqual((found.status, found.details), (Status.UNKNOWN, expected.details))
        self.assertEqual((found.floor, found.share), (self.FOUND.fill, 0.5))

    def test_a_failure_resting_on_a_setting_not_read_stays_a_failure(self) -> None:
        found = self._unsettled(Result.failed("bad"))
        self.assertEqual((found.status, found.message), (Status.FAIL, "bad"))


class CombinedTests(unittest.TestCase):
    PASSED, FAILED, SKIPPED = Result.passed("fine"), Result.failed("bad"), Result.skipped("n/a")

    def _combined(self, results: dict[str, Result]) -> Result:
        return combined(results, label=lambda key, _keys: key.upper(), none="nothing judged")

    def test_one_result_when_all_agree(self) -> None:
        self.assertEqual(self._combined({"c": self.PASSED, "d": self.PASSED}), self.PASSED)

    def test_skipped_results_are_left_out_unless_all_are(self) -> None:
        self.assertEqual(self._combined({"c": self.SKIPPED, "d": self.FAILED}), self.FAILED)
        self.assertEqual(self._combined({"c": self.SKIPPED, "d": self.SKIPPED}), self.SKIPPED)

    def test_results_that_differ_are_labelled_and_the_worst_wins(self) -> None:
        found = self._combined({"c": self.PASSED, "d": self.FAILED})
        self.assertEqual(found, Result(status=Status.FAIL, message="C: fine; D: bad"))
        self.assertEqual(found.histogram, (((), 0.5), (("absent",), 0.5)))  # C's lines still fill

    def test_results_that_differ_only_in_their_lines_keep_each_subjects_lines(self) -> None:
        """Equal by message and status, but C fills nothing and D half: the lines are the mean of both (review of
        PR 94)."""
        none = Result(status=Status.FAIL, message="bad", lines=((("absent",), 1.0),))
        half = Result(status=Status.FAIL, message="bad", lines=(((), 0.5), (("absent",), 0.5)))
        found = self._combined({"c": none, "d": half})
        self.assertEqual(sorted(found.histogram), [((), 0.25), (("absent",), 0.75)])

    def test_labels_see_the_keys_that_are_kept(self) -> None:
        """A label may depend on what else is named: `judged` names a language only when several are."""
        kept: list[tuple[str, ...]] = []

        def label(key: str, keys: tuple[str, ...]) -> str:
            kept.append(keys)
            return key

        combined({"c": self.SKIPPED, "d": self.PASSED, "e": self.FAILED}, label=label, none="")
        self.assertEqual(kept, [("d", "e"), ("d", "e")])

    def test_nothing_judged(self) -> None:
        self.assertEqual(self._combined({}), Result.skipped("nothing judged"))


def _passes(answer: ToolAnswer, /, *, allow_unknown: bool = False) -> Result:
    return Result.passed("ok")


# What the judge sees running a check twice, without and with `allow_unknown`: each language's answer in turn.
_JUDGED = [
    ("Go", "format", "check", False),
    ("Python", "format", "check", False),
    ("Go", "format", "check", True),
    ("Python", "format", "check", True),
]


_PYTHON_PRODUCT = {"pyproject.toml": "[project]\nname = 'shop'\n", "src/shop/__init__.py": "x = 1\n" * 9}


_TYPES = {"package.json": '{"name": "t", "types": "index.d.ts"}', "index.d.ts": "export declare function f(): void;\n"}
_DECLARED = "declarations hold nothing that executes: index.d.ts (1 line) not asked"


class SkippedFilesTests(unittest.TestCase):
    """A unit whose code a check skips all of is SKIP; beside code it judges, the skipped files are named."""

    def _run(self, files: Mapping[str, str]) -> Result:
        with temp_project({**files, **ci("npm test")}) as root:
            return run_check(coverage, make_context(root))

    def test_a_unit_of_skipped_files_alone_is_skip(self) -> None:
        self.assertEqual(self._run(_TYPES), Result.skipped(_DECLARED))

    def test_skipped_files_beside_code_are_named(self) -> None:
        result = self._run({**_TYPES, "index.ts": "export function f(): void {}\n"})
        self.assertIs(result.status, Status.FAIL)
        self.assertIn(_DECLARED, result.details)

    def test_each_unit_is_skipped_by_its_own_files(self) -> None:
        files = {f"a/{path}": text for path, text in _TYPES.items()}
        files |= {"b/package.json": '{"name": "b"}', "b/index.ts": "export function f(): void {}\n"}
        statuses = {place.unit: place.result.status for place in self._run(files).places}
        self.assertEqual(statuses, {"a": Status.SKIP, "b": Status.FAIL})


class ScheduledRunTests(unittest.TestCase):
    """A check that accepts a schedule passes a run only after merge; the others warn (docs/rules.md section 5)."""

    def test_a_scheduled_run_counts_where_a_schedule_is_accepted(self) -> None:
        crate = {"Cargo.toml": "[package]\nname = 'a'\nversion = '0.1.0'\n", "src/lib.rs": "pub fn f() {}\n"}
        steps = "    steps:\n      - run: cargo mutants\n"
        workflow = f"on:\n  schedule:\n    - cron: '0 6 * * 1'\njobs:\n  m:\n    runs-on: ubuntu-latest\n{steps}"
        with temp_project({**crate, ".github/workflows/m.yml": workflow}) as root:
            result = run_check(checks_named("mutation-testing")[0], make_context(root))
        self.assertEqual(
            (result.status, result.message),
            (Status.PASS, "cargo-mutants runs after merge, which counts for this check"),
        )


class AnsweredCheckTests(unittest.TestCase):
    def _check(self, *, aspect: str | None = None, languages: Callable[[], frozenset[str]] | None = None) -> Check:
        return answered_check(
            name="x",
            description="x",
            answers=aspect_answers("format", "check"),
            judge=_passes,
            aspect=aspect,
            languages=languages,
        )

    def _places(
        self,
        files: dict[str, str],
        name: str,
        auxiliary_unit: Callable[[ToolAnswer], bool] | None,
        auxiliary: tuple[str, ...] = (),
    ) -> list[tuple[str, tuple[str, ...]]]:
        """Each place's unit and auxiliary names, from a check built here (not at import, so that it is tested)."""
        check = answered_check(
            name=name,
            description=name,
            answers=aspect_answers(ANALYSIS, CHECKS),
            judge=_passes,
            aspect=ANALYSIS,
            auxiliary_unit=auxiliary_unit,
        )
        with temp_project({**files, **ci("ruff check .")}) as root:
            return [
                (place.unit, place.auxiliary) for place in check.run(make_context(root, auxiliary=auxiliary)).places
            ]

    def test_a_check_asked_of_auxiliary_code_judges_tests_beside_the_product_apart(self) -> None:
        """#714: static-analysis is asked of auxiliary code, so of tests beside the product, in a place of their own."""
        files = {**_PYTHON_PRODUCT, "tests/test_shop.py": "def test_a():\n    assert 1\n"}
        self.assertEqual(self._places(files, "static-analysis", None), [(".", ()), (".", ("only in test code",))])

    def test_a_check_keeps_the_auxiliary_units_it_is_told_to(self) -> None:
        """A check not asked of auxiliary code judges the auxiliary units its `auxiliary_unit` keeps."""
        files = {
            **_PYTHON_PRODUCT,
            "tests/pyproject.toml": "[project]\nname = 'shop-tests'\n",
            "tests/test_shop.py": "def test_a():\n    assert 1\n",
        }
        self.assertEqual(self._places(files, "x", None), [(".", ())])
        self.assertEqual(self._places(files, "x", lambda _: True), [(".", ()), ("tests", ("only in test code",))])

    def test_a_check_not_asked_of_auxiliary_code_keeps_no_named_unit(self) -> None:
        """Named auxiliary code is not asked tests-run, even as a unit with tests of its own (section 3, #714)."""
        files = {
            **_PYTHON_PRODUCT,
            "tools/pyproject.toml": "[project]\nname = 'tools'\n",
            "tools/t/__init__.py": "y = 1\n",
            "tools/tests/test_t.py": "def test_t():\n    assert 1\n",
        }
        self.assertEqual(self._places(files, "x", lambda _: True, auxiliary=("tools/",)), [(".", ())])

    def test_an_aspect_names_the_languages_its_tools_handle(self) -> None:
        check = self._check(aspect="format")
        self.assertEqual(check.aspect, "format")
        self.assertEqual(check.languages, handling("format")())
        self.assertIn("Python", check.languages)

    def test_languages_may_be_given_without_an_aspect(self) -> None:
        check = self._check(languages=lambda: frozenset({"Zig"}))
        self.assertIsNone(check.aspect)
        self.assertEqual(check.languages, frozenset({"Zig"}))

    def test_running_the_check_judges_each_ecosystem_s_answers(self) -> None:
        seen: list[tuple[str, str, str, bool]] = []

        def judge(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
            seen.append((answer.language, answer.aspect, answer.level, allow_unknown))
            return Result.passed(f"{answer.language} ok")

        check = answered_check(
            name="x",
            description="what x checks",
            answers=aspect_answers("format", "check"),
            judge=judge,
            aspect="format",
            aliases=("old-x",),
        )
        self.assertEqual((check.name, check.description, check.aliases), ("x", "what x checks", ("old-x",)))
        with temp_project({"a.py": "x = 1\n", "b.go": "package b\n"}) as root:
            result = check.run(make_context(root))
            allowed = check.run(make_context(root, Options(allow_unknown=True)))
        # The judge names no tool, so no run reaches the code (reach, rule 4).
        message = "Go: Go ok, but on none of this code; Python: Python ok, but on none of this code"
        self.assertEqual((result.status, result.message), (Status.FAIL, message))
        self.assertEqual(allowed.message, result.message)
        self.assertEqual(seen, _JUDGED)

    def test_an_aspect_or_languages_is_required(self) -> None:
        with self.assertRaisesRegex(TypeError, "aspect or languages"):
            self._check()


def _answer(language: str, unit: str, *tools: str) -> ToolAnswer:
    return ToolAnswer(
        aspect="format",
        language=language,
        unit=unit,
        level="check",
        answer=Answer.YES,
        runs=tuple(Ran(name=tool, levels=frozenset({"check"})) for tool in tools),
    )


class ToolAnswerTests(unittest.TestCase):
    def test_settings_not_read_for_one_language_hide_nothing_of_another(self) -> None:
        tool = Tool(name="lint", languages=frozenset({"A", "B"}), can={"audit": {}}, claims=lambda command, facts: None)
        settings = Unknown(
            origin=Origin(path="lint.toml"),
            subject="the lint settings",
            reason="no TOML",
            hides="settings",
            tools=("lint",),
            languages=frozenset({"A"}),
        )
        step = Unknown(origin=Origin(path="ci.yml"), subject="a step", reason="not read")
        unread = ("the lint settings: no TOML (lint.toml)", "a step: not read (ci.yml)")
        asked = ToolAnswer(
            aspect="audit", language="A", level="x", answer=Answer.UNKNOWN, known=(KnownTool(name="lint", can={}),)
        )
        answers = [tool_answer("audit", "x", language, Facts([settings, step]), [tool]) for language in "AB"]
        expected = [
            replace(asked, unknowns=unread, unknown_definitions=unread[:1]),
            replace(asked, language="B", unknowns=unread[1:]),
        ]
        self.assertEqual(answers, expected)


class ExtendedAnswersTests(unittest.TestCase):
    """A question that adds to a tool answer (`extended`) keeps what was asked and extends each unit's answer."""

    def test_each_unit_s_answer_is_extended_with_the_facts_asked_about(self) -> None:
        facts = Facts()
        asked = ToolAnswer(aspect="format", language="C++", unit="lib", level="check", answer=Answer.NO)
        found = LanguageAnswers(language="C++", units=(asked,), auxiliary={"lib": ("scripts",)})
        nothing = LanguageAnswers[ToolAnswer](language="", units=())

        def answers(language: str, given: Facts) -> LanguageAnswers[ToolAnswer]:
            return found if language == "C++" and given is facts else nothing

        def extend(answer: ToolAnswer, given: Facts) -> ToolAnswer:
            return replace(answer, level="extended" if given is facts else "")

        expected = replace(found, units=(replace(asked, level="extended"),))
        self.assertEqual(extended(answers, extend)("C++", facts), expected)


class PlacesTests(unittest.TestCase):
    def _judged(
        self,
        answers_by_place: dict[tuple[str, str], ToolAnswer],
        statuses: dict[tuple[str, str], Result],
        files: dict[str, str] | None = None,
        auxiliary: dict[str, dict[str, tuple[str, ...]]] | None = None,
        named: tuple[str, ...] = (),
    ) -> Result:
        def answers(language: str, facts: Facts) -> LanguageAnswers[ToolAnswer]:
            return LanguageAnswers(
                language=language,
                units=tuple(a for (lang, _), a in answers_by_place.items() if lang == language),
                auxiliary=(auxiliary or {}).get(language, {}),
            )

        def judge(answer: ToolAnswer, /, *, allow_unknown: bool = False) -> Result:
            return statuses[(answer.language, answer.unit)]

        with temp_project(files or {"a.c": "", "b.cpp": ""}) as root:
            context = make_context(root, auxiliary=named)
            return judged(frozenset({"C", "C++"}), context, answers, judge, "formatting")

    def test_a_place_weighs_each_language_by_its_product_lines(self) -> None:
        """30 lines of C pass and 10 of C++ fail: the place fills 0.75 (#930)."""
        both = {("C", "."): _answer("C", ".", "clang-format"), ("C++", "."): _answer("C++", ".", "clang-format")}
        statuses = {("C", "."): Result.passed("fine"), ("C++", "."): Result.failed("bad")}
        # Another unit's lines (lib/'s C++) weigh nothing here.
        lib = {"CMakeLists.txt": "project(app C CXX)\n", "lib/meson.build": "project('lib', 'cpp')\n"}
        files = {"a.c": "int x;\n" * 30, "b.cpp": "int y;\n" * 10, **lib, "lib/c.cpp": "int z;\n" * 200}
        result = self._judged(both, statuses, files=files)
        [placed] = result.places
        self.assertAlmostEqual(placed.result.fill, 0.75)

    def test_a_unit_s_languages_that_agree_are_named_together(self) -> None:
        places = {
            (language, unit): _answer(language, unit, "clang-format")
            for language, unit in (("C", "."), ("C++", "."), ("C", "lib"))
        }
        statuses = {
            ("C", "."): Result.passed("fine"),
            ("C++", "."): Result.passed("fine"),
            ("C", "lib"): Result.failed("bad"),
        }
        files = {"a.c": "", "b.cpp": "", "lib/CMakeLists.txt": "project(lib C)\n", "lib/c.c": "", "CMakeLists.txt": ""}
        result = self._judged(places, statuses, files=files)
        self.assertIn("C and C++", result.message)

    def test_a_language_of_auxiliary_code_is_named_so_in_its_place(self) -> None:
        both = {("C", "."): _answer("C", ".", "clang-format"), ("C++", "."): _answer("C++", ".", "clang-format")}
        statuses = {("C", "."): Result.passed("fine"), ("C++", "."): Result.failed("bad")}
        result = self._judged(both, statuses, auxiliary={"C": {".": ("tests",)}})
        # Its C++ is product: C has a place of its own (#934).
        self.assertEqual(
            [(placed.result.message, placed.auxiliary) for placed in result.places], [("bad", ()), ("fine", ("tests",))]
        )
        self.assertEqual(result.message, f"C ({auxiliary_label(('tests',))}): fine; C++: bad")

    def test_a_unit_of_auxiliary_code_alone_is_named_so_in_its_place(self) -> None:
        units = {
            ("C", "tests"): _answer("C", "tests", "clang-format"),
            ("C", "docs"): _answer("C", "docs", "clang-format"),
        }
        statuses = {place: Result.passed("fine") for place in units}
        result = self._judged(units, statuses, auxiliary={"C": {"tests": ("tests",), "docs": ("docs",)}})
        self.assertEqual(
            {placed.unit: placed.auxiliary for placed in result.places}, {"tests": ("tests",), "docs": ("docs",)}
        )

    def test_no_unit_in_the_languages_skips_saying_so(self) -> None:
        result = self._judged({}, {})
        self.assertEqual(
            (result.status, result.message), (Status.SKIP, "no unit of the project is written in these languages")
        )

    def test_one_place_per_unit_with_the_tools_that_ran(self) -> None:
        result = self._judged(
            {("C", "."): _answer("C", ".", "clang-format"), ("C++", "."): _answer("C++", ".", "clang-format", "other")},
            {("C", "."): Result.passed("fine"), ("C++", "."): Result.failed("bad")},
        )
        self.assertEqual(result, Result(status=Status.FAIL, message="C: fine; C++: bad"))
        self.assertEqual(result.histogram, (((), 0.5), (("absent",), 0.5)))
        self.assertEqual(
            result.places,
            (
                Placed(
                    ecosystem="",
                    unit=".",
                    result=Result(status=Status.FAIL, message="C: fine; C++: bad"),
                    tools=("clang-format", "other"),
                ),
            ),
        )

    def test_a_unit_with_product_and_auxiliary_languages_has_a_place_for_each(self) -> None:
        """#934: C that --auxiliary names fails beside passing C++ in one unit; only its own place is auxiliary."""
        result = self._judged(
            {("C", "."): _answer("C", ".", "astyle"), ("C++", "."): _answer("C++", ".", "clang-format")},
            {("C", "."): Result.failed("bad"), ("C++", "."): Result.passed("fine")},
            auxiliary={"C": {".": ("scripts",)}},
        )
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            [(place.unit, place.result.status, place.tools, place.auxiliary) for place in result.places],
            [(".", Status.PASS, ("clang-format",), ()), (".", Status.FAIL, ("astyle",), ("scripts",))],
        )
        # With no lines the product code weighs it all; with lines, each its languages' share.
        self.assertEqual([place.part for place in result.places], [1.0, 0.0])
        lines = self._judged(
            {("C", "."): _answer("C", ".", "astyle"), ("C++", "."): _answer("C++", ".", "clang-format")},
            {("C", "."): Result.failed("bad"), ("C++", "."): Result.passed("fine")},
            auxiliary={"C": {".": ("scripts/",)}},
            files={
                "scripts/a.c": "int x;\n" * 10,
                "b.cpp": "int y;\n" * 30,
                # Another unit's lines weigh nothing here.
                "CMakeLists.txt": "project(app C CXX)\n",
                "lib/meson.build": "project('lib', 'c')\n",
                "lib/c.c": "int z;\n" * 200,
            },
            named=("scripts/",),
        )
        self.assertEqual([place.part for place in lines.places], [0.75, 0.25])

    def test_auxiliary_languages_of_one_unit_share_a_place_each_named(self) -> None:
        result = self._judged(
            {("C", "."): _answer("C", ".", "astyle"), ("C++", "."): _answer("C++", ".", "clang-format")},
            {("C", "."): Result.failed("bad"), ("C++", "."): Result.passed("fine")},
            auxiliary={"C": {".": ("scripts",)}, "C++": {".": ("scripts",)}},
        )
        [placed] = result.places
        label = auxiliary_label(("scripts",))
        self.assertEqual(placed.result.message, f"C ({label}): bad; C++ ({label}): fine")
        self.assertEqual(placed.auxiliary, ("scripts",))

    def test_coverage_places_name_the_tools_of_every_granularity_once(self) -> None:
        answer = CoverageAnswer(
            language="C",
            granularities={
                Granularity.LINE: GranularityAnswer(answer=Answer.YES, tools=("gcovr",)),
                Granularity.BRANCH: GranularityAnswer(answer=Answer.YES, tools=("gcovr", "lcov")),
            },
        )

        def answers(language: str, facts: Facts) -> LanguageAnswers[CoverageAnswer]:
            return LanguageAnswers(language=language, units=(answer,))

        with temp_project({"a.c": ""}) as root:
            result = judged(
                frozenset({"C"}), make_context(root), answers, lambda found, /, **_: Result.passed("ok"), "coverage"
            )
        self.assertEqual([placed.tools for placed in result.places], [("gcovr", "lcov")])

    def test_places_do_not_take_part_in_equality_and_survive_with_details(self) -> None:
        placed = Placed(ecosystem="X", unit=".", result=Result.passed("ok"))
        with_places = Result(status=Status.PASS, message="ok", places=(placed,))
        self.assertEqual(with_places, Result.passed("ok"))
        self.assertEqual(with_places.with_details("more").places, (placed,))

    def test_by_ecosystem_names_the_places_and_makes_one_of_a_plain_result(self) -> None:
        inner = Result(
            status=Status.PASS,
            message="ok",
            places=(Placed(ecosystem="", unit="lib", result=Result.passed("ok"), tools=("t",)),),
        )
        result = by_ecosystem({CXX: inner, PYTHON: Result.skipped("n/a")})
        self.assertEqual(result, Result.passed("ok"))
        self.assertEqual(
            result.places,
            (
                Placed(ecosystem="C++", unit="lib", result=Result.passed("ok"), tools=("t",)),
                Placed(ecosystem="Python", unit="", result=Result.skipped("n/a")),
            ),
        )

    def test_one_judged_ecosystem_of_auxiliary_code_alone_is_labelled(self) -> None:
        place = Placed(ecosystem="", unit="tools", result=Result.failed("bad"), auxiliary=("tools",))
        auxiliary = Result(status=Status.FAIL, message="bad", places=(place,))
        self.assertEqual(
            by_ecosystem({CXX: auxiliary, PYTHON: Result.skipped("n/a")}).message, "C++ (auxiliary: tools): bad"
        )
        # Skipped as a whole, it says nothing of the auxiliary code.
        skipped = Result(status=Status.SKIP, message="n/a", places=(replace(place, result=Result.skipped("n/a")),))
        self.assertEqual(by_ecosystem({CXX: skipped, PYTHON: Result.skipped("n/a")}).status, Status.SKIP)
        self.assertEqual(by_ecosystem({CXX: skipped, PYTHON: Result.skipped("n/a")}).message, "n/a")

    def test_an_ecosystem_asked_of_no_language_is_named_by_its_label(self) -> None:
        results = {CXX: Result.failed("bad"), PYTHON: Result.passed("ok")}
        self.assertEqual(
            by_ecosystem(results, asked={CXX: frozenset({"C", "C++"})}).message, "C and C++: bad; Python: ok"
        )
        self.assertEqual(by_ecosystem(results, asked={CXX: frozenset()}).message, "C++: bad; Python: ok")


class LabelledNotesTests(unittest.TestCase):
    def test_a_note_is_an_item_named_once_where_it_was_written(self) -> None:
        """#786: a note of Elixir and of its tests is Elixir's, and keeps its file and line."""
        from project_validator.judging import labelled

        note = Detail("cannot read mix.exs", file="mix.exs", line=3)
        results = {"Elixir": Result.passed("ok").noted(note), "Elixir (tests only)": Result.passed("ok").noted(note)}
        [found] = labelled(results).notes
        self.assertEqual(
            (found, getattr(found, "file", None), getattr(found, "line", None)),
            ("Elixir: cannot read mix.exs", "mix.exs", 3),
        )


class CompilingTests(unittest.TestCase):
    def test_up_to_three_targets_compiling_the_files_are_named(self) -> None:
        """#727: the targets compiling the paths without the setting; an answer that keeps none names no target."""
        from types import SimpleNamespace

        from project_validator.judging import _compiling

        without = (("a.c", "app"), ("b.c", "lib"), ("c.c", "x"), ("d.c", "y"))
        # An answer that is no unit answer keeps no target.
        self.assertEqual(_compiling(object(), ["a.c"]), "a target compiles")  # type: ignore[arg-type]
        cases = (
            (["a.c"], "app compiles"),
            (["a.c", "b.c", "c.c"], "app, lib and x compile"),
            (["a.c", "b.c", "c.c", "d.c"], "4 targets compile"),
        )
        for paths, said in cases:
            with self.subTest(paths=paths):
                self.assertEqual(_compiling(SimpleNamespace(without=without), paths), said)


PRODUCT = MappingProxyType(
    {
        "pyproject.toml": "[project]\nname = 'app'\n\n[tool.ruff]\nline-length = 100\n",
        "src/app.py": "",
        ".github/workflows/ci.yml": "jobs:\n  lint:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: ruff check .\n",
    }
)
BENCHMARK = MappingProxyType(
    {"benches/Cargo.toml": "[package]\nname = 'bench'\nversion = '0.1.0'\n", "benches/src/lib.rs": ""}
)


class AuxiliaryUnitTests(unittest.TestCase):
    """A unit of tests or templates, and a documentation site beside product code, are auxiliary: labelled, half
    weight, their FAIL a FAIL (#934); benchmarks are product (docs/rules.md section 3)."""

    def _result(self, files: Mapping[str, str]) -> Result:
        with temp_project(files) as root:
            return static_analysis.run(make_context(root))

    def test_units_are_auxiliary_only_beside_a_product_unit_with_code_of_its_own(self) -> None:
        def unit(directory: str, role: str, *languages: str) -> Unit:
            return Unit(origin=Origin(path=directory), build_systems=(), languages=frozenset(languages), role=role)

        tests, templates = unit("tests", "test", "Python"), unit("templates", "template", "Python")
        # A product with code: every unit of tests is auxiliary, code or not; a template is product in its language
        # (#811).
        self.assertEqual(
            auxiliary_unit_roles(Facts([unit(".", "product", "C++"), tests, templates])), {"tests": "test"}
        )
        # A product with no code of its own: the tests are the code, not auxiliary.
        self.assertEqual(auxiliary_unit_roles(Facts([unit(".", "product"), tests])), {})

    def test_a_benchmark_units_failure_beside_a_passing_product_fails(self) -> None:
        result = self._result({**PRODUCT, **BENCHMARK})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("Rust: no static analyzer runs", result.message, result)
        self.assertFalse(any("auxiliary code" in detail for detail in result.details), result)
        self.assertFalse(any("benches is benchmark code" in detail for detail in result.details), result)

    def test_a_template_units_failure_beside_a_passing_product_fails_as_product(self) -> None:
        """A template is product in its target language (#811)."""
        template = {"template/Cargo.toml": "[package]\nname = 'new'\nversion = '0.1.0'\n", "template/src/lib.rs": ""}
        result = self._result({**PRODUCT, **template})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("Rust: no static analyzer runs", result.message)
        [rust] = [place for place in result.places if place.ecosystem == "Rust"]
        self.assertEqual(rust.auxiliary, ())

    def test_a_benchmark_unit_alone_is_judged_as_it_is(self) -> None:
        result = self._result(BENCHMARK)
        self.assertEqual(result.status, Status.FAIL, result)

    def test_a_documentation_site_alone_is_judged_as_it_is(self) -> None:
        """Sphinx's conf.py is Python but not product code."""
        docs = {"conf.py": 'project = "guide"\n', "index.rst": "Guide\n=====\n"}
        ci = {".github/workflows/ci.yml": PRODUCT[".github/workflows/ci.yml"]}
        result = self._result({**docs, **ci})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertEqual([place.auxiliary for place in result.places], [()] * len(result.places))

    def test_a_documentation_site_beside_a_product_in_another_language_is_auxiliary(self) -> None:
        """The site's own Python (conf.py) is no product language: the Rust crate is."""
        crate = {"Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n", "src/lib.rs": ""}
        docs = {"docs/conf.py": 'project = "app"\n', "docs/index.rst": "App\n===\n"}
        result = self._result({**crate, **docs})
        [site] = [place for place in result.places if place.ecosystem == "Documentation site"]
        self.assertEqual(site.auxiliary, ("only in docs code",))

    def test_a_documentation_sites_failure_beside_a_passing_product_fails_as_auxiliary_code(self) -> None:
        docs = {"docs/conf.py": 'project = "app"\n', "docs/index.rst": "App\n===\n"}
        result = self._result({**PRODUCT, **docs})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertEqual(
            [(place.ecosystem, place.auxiliary) for place in result.places],
            [("Documentation site", ("only in docs code",)), ("Python", ())],
        )


class AfterMergeTests(unittest.TestCase):
    def test_a_run_only_after_merge_warns_where_a_schedule_is_not_accepted(self) -> None:
        """Ground-truth rule 5: static analysis must run before merge; a nightly run is late."""
        nightly = "on:\n  schedule:\n    - cron: '0 6 * * 1'\njobs:\n  lint:\n    runs-on: ubuntu-latest\n"
        files = {"a.py": "x = 1\n", ".github/workflows/n.yml": nightly + "    steps:\n      - run: ruff check .\n"}
        with temp_project(files) as root:
            result = static_analysis.run(make_context(root))
        self.assertEqual(
            (result.status, result.message, result.causes),
            (Status.WARN, "ruff check runs only after merge", ("after-merge",)),
        )


class NotEnforcedTests(unittest.TestCase):
    """A failure whose tools run but cannot fail CI, as each rung says it."""

    FAILED = Result.failed("no gate")

    def _said(self, *tools: tuple[str, str], check: str = "static-analysis") -> Result:
        return not_enforced(self.FAILED, Advised(tools), check)

    def test_the_other_runs_that_cannot_gate_are_counted_once_each(self) -> None:
        one_more = self._said(("ruff", "continue-on-error"), ("ruff", "allow_failure"), ("mypy", "continue-on-error"))
        self.assertEqual(one_more.message, "ruff cannot fail CI (continue-on-error) (and 1 more run that cannot gate)")
        two_more = self._said(("ruff", "continue-on-error"), ("mypy", "x"), ("pylint", "y"))
        self.assertEqual(two_more.message, "ruff cannot fail CI (continue-on-error) (and 2 more runs that cannot gate)")
        self.assertEqual(self._said(("ruff", "continue-on-error")).message, "ruff cannot fail CI (continue-on-error)")

    def test_weaker_runs_are_named_together_with_each_reason_once(self) -> None:
        found = self._said(("ruff", CORRECTS), ("black", UNMAINTAINED), ("ruff", CORRECTS))
        self.assertEqual(
            (found.status, found.message, found.causes),
            (
                Status.WARN,
                "ruff, black runs, but corrects what it can and fails only on the rest; is unmaintained",
                ("fix-mode",),
            ),
        )

    def test_a_run_on_a_label_says_so_without_its_it(self) -> None:
        found = self._said(("ruff", ON_LABEL))
        self.assertEqual(
            (found.status, found.message, found.causes),
            (
                Status.WARN,
                "ruff runs only when a pull request is labelled, so it warns: a change nobody labels is not checked",
                ("labelled-pr",),
            ),
        )

    def test_runs_after_merge_are_named_together_and_pass_where_a_schedule_counts(self) -> None:
        late = (("ruff", AFTER_MERGE), ("mypy", AFTER_MERGE))
        warned = self._said(*late)
        self.assertEqual((warned.status, warned.message), (Status.WARN, "ruff, mypy runs only after merge"))
        passed = self._said(*late, check="fuzz-testing")
        self.assertEqual(
            (passed.status, passed.message, len(passed.details)),
            (Status.PASS, "ruff, mypy runs after merge, which counts for this check", 2),
        )


if __name__ == "__main__":
    unittest.main()


class MergedPlaceTests(unittest.TestCase):
    def test_languages_with_one_result_are_named_in_order(self) -> None:
        """#738: one order everywhere, whatever order the results come in."""
        from project_validator.judging import _merged

        result = Result.failed("no static analyzer runs")
        merged = _merged({("CMake", ".", ()): result, ("C", ".", ()): result, ("C++", ".", ()): result})
        self.assertEqual(list(merged), [("C, C++ and CMake", ".", ())])

    def test_labels_giving_one_text_are_named_in_order(self) -> None:
        """#738: as for places, the labels of one message keep one order."""
        from project_validator.judging import _joined

        joined = _joined([("CMake", "no static analyzer runs"), ("C", "no static analyzer runs"), ("C++", "x")])
        self.assertEqual(joined, [("C and CMake", "no static analyzer runs"), ("C++", "x")])
        # By language only: one language's places keep their order, the root first.
        places = _joined([("TOML in the root", "1 file parses"), ("TOML in fuzz (tests only)", "1 file parses")])
        self.assertEqual(places, [("TOML in the root and TOML in fuzz (tests only)", "1 file parses")])


class EcosystemLabelTests(unittest.TestCase):
    def test_an_ecosystem_judged_only_in_auxiliary_code_says_so(self) -> None:
        """Its label names the auxiliary code (`Python (tests only)`); a result with product places does not (#914)."""
        from project_validator.judging import _ecosystem_label

        failed = Result.failed("x")
        tests = Placed(ecosystem="Python", unit=".", result=failed, auxiliary=("tests",))
        product = Placed(ecosystem="Python", unit="lib", result=failed)
        self.assertEqual(
            [_ecosystem_label(PYTHON, replace(failed, places=places)) for places in ((tests,), (tests, product))],
            [place_name("Python", auxiliary=("tests",)), "Python"],
        )
