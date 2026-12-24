"""Policies compared on their whole results, not only the status (upstream #305)."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any

from project_validator.core import Result
from project_validator.facts.analysis import CHECKS, TYPE_CHECK, Strictness
from project_validator.policy import unknown
from project_validator.policy.analysis import judge_analysis, judge_type_checking
from project_validator.policy.ci_lint import judge_ci_lint
from project_validator.policy.declaration import judge_schema_declared
from project_validator.policy.license import judge_license
from project_validator.policy.limits import judge_limits
from project_validator.policy.testing import judge_tests
from project_validator.policy.updates import judge_reused
from project_validator.questions import Answer
from project_validator.questions.ci_lint import CiLintAnswer, ProviderLinting
from project_validator.questions.declaration import DeclarationAnswer
from project_validator.questions.license import LicenseAnswer
from project_validator.questions.tooling import KnownTool, Ran, ToolAnswer
from project_validator.questions.updates import Configured, ReusedAnswer

NOTED = "test data, not judged: t/x.json: no $schema"


class SchemaDeclaredResultTests(unittest.TestCase):
    def judge(
        self, *, declared: tuple[str, ...] = (), problems: tuple[str, ...] = (), outdated: tuple[str, ...] = ()
    ) -> Result:
        answer = DeclarationAnswer(
            language="JSON Schema",
            what="$schema",
            declared=declared,
            problems=problems,
            outdated=outdated,
            test_problems=("t/x.json: no $schema",),
        )
        return judge_schema_declared(answer, allow_unknown=False)

    def test_a_problem_s_path_ends_at_its_last_no(self) -> None:
        """A file whose name holds `: no ` is named whole."""
        found = self.judge(problems=("x: no y.json: no $schema",))
        self.assertEqual(found.details[-2], "declare $schema in x: no y.json")

    def test_undeclared_schemas_fail_with_each_problem_then_the_outdated_and_the_test_data(self) -> None:
        self.assertEqual(
            self.judge(problems=("a.json: no $schema", "b.json: no $schema"), outdated=("c.json: draft-04",)),
            Result.failed(
                "2 JSON Schema files do not declare their $schema",
                "a.json: no $schema",
                "b.json: no $schema",
                "c.json: draft-04",
                "declare $schema in a.json, b.json",
                NOTED,
            ),
        )

    def test_nothing_to_judge_passes_noting_the_test_data(self) -> None:
        self.assertEqual(self.judge(), Result.passed("no JSON Schema file to judge", NOTED))

    def test_a_superseded_dialect_warns_with_each_file_and_the_test_data(self) -> None:
        self.assertEqual(
            self.judge(declared=("a.json", "b.json"), outdated=("b.json: draft-04",)),
            Result.warned(
                "1 JSON Schema file declares a superseded $schema",
                "b.json: draft-04",
                "update b.json to a current $schema",
                NOTED,
                cause="core-only",
            ),
        )
        self.assertEqual(
            self.judge(declared=("a.json",)), Result.passed("1 JSON Schema file declares its $schema", NOTED)
        )


class LicenseResultTests(unittest.TestCase):
    def test_an_unrecognised_license_file_warns_naming_the_others_licenses(self) -> None:
        files: tuple[tuple[str, frozenset[str]], ...] = (
            ("LICENSE.note", frozenset()),
            ("LICENSE", frozenset({"MIT"})),
            ("COPYING", frozenset({"Apache-2.0"})),
        )
        answer = LicenseAnswer(language="R", answer=Answer.NO, files=files)
        self.assertEqual(
            judge_license(answer, allow_unknown=False),
            Result.warned(
                "the license in LICENSE.note is not recognised (the others hold Apache-2.0, MIT)",
                "use the license's standard text, or add an SPDX-License-Identifier line",
                cause="core-only",
            ),
        )
        alone = LicenseAnswer(language="R", answer=Answer.NO, files=(("A", frozenset()), ("B", frozenset())))
        self.assertEqual(judge_license(alone, allow_unknown=False).message, "the license in A, B is not recognised")


class LimitsResultTests(unittest.TestCase):
    def test_limiters_ci_runs_without_their_limit_on_fail_naming_each(self) -> None:
        known = (
            KnownTool(name="lizard", can={"limits": "lizard -L 50"}, describe="lizard -L"),
            KnownTool(
                name="eslint's max-lines-per-function", can={"limits": "eslint"}, describe="max-lines-per-function"
            ),
            KnownTool(name="other", can={"limits": "other"}, describe="other's limit"),
        )
        runs = (
            Ran(name="lizard", levels=frozenset()),
            Ran(name="eslint's max-lines-per-function", levels=frozenset({"runs"})),
        )
        answer = ToolAnswer(
            aspect="limits", language="JavaScript", level="limits", answer=Answer.NO, runs=runs, known=known
        )
        self.assertEqual(
            judge_limits(answer, allow_unknown=False),
            Result.failed(
                "CI runs lizard, but without a function length limit; eslint, but its max-lines-per-function rule"
                " is off or has no limit; set lizard -L or max-lines-per-function",
                "set lizard -L or max-lines-per-function",
            ),
        )


_ANALYZERS = (
    KnownTool(name="tidy", can={CHECKS: "tidy"}, required=True, needs_definition=True),
    KnownTool(name="check", can={CHECKS: "check"}, required=True, needs_definition=True),
)
_RUN_BOTH = "consider running tidy and check in CI"


def _analysis(answer: Answer, **fields: Any) -> ToolAnswer:
    given = {"known": _ANALYZERS, **fields}
    return ToolAnswer(aspect="analysis", language="C++", level=CHECKS, answer=answer, **given)


class AnalysisResultTests(unittest.TestCase):
    def test_what_two_analyzers_lack_is_said_of_each(self) -> None:
        runs = tuple(Ran(name=name, levels=frozenset({CHECKS})) for name in ("tidy", "check"))
        defaults = "{} has no configuration of its checks, so it runs only its defaults"
        self.assertEqual(
            judge_analysis(_analysis(Answer.YES, runs=runs), allow_unknown=False),
            Result.warned(
                f"tidy and check run, but {defaults.format('tidy')}; {defaults.format('check')}",
                _RUN_BOTH,
                cause="core-only",
            ),
        )
        idle = _analysis(Answer.NO, defined=(("tidy", ("a",)), ("check", ("b",))))
        self.assertEqual(
            judge_analysis(idle, allow_unknown=False),
            Result.failed(
                "tidy is configured (a) but does not run; check is configured (b) but does not run", _RUN_BOTH
            ),
        )

    def test_an_answer_not_known_or_impossible_is_settled_first(self) -> None:
        unread = _analysis(Answer.UNKNOWN, unknowns=("u",))
        self.assertEqual(
            judge_analysis(unread, allow_unknown=False),
            unknown("whether CI runs a static analyzer", ("u",), _RUN_BOTH),
        )
        self.assertEqual(
            judge_analysis(unread, allow_unknown=True), Result.failed("no static analyzer runs", _RUN_BOTH)
        )
        impossible = _analysis(Answer.IMPOSSIBLE, known=())
        self.assertEqual(
            judge_analysis(impossible, allow_unknown=False), Result.skipped("no known static analyzer handles C++")
        )
        # With nothing to suggest, no hint.
        self.assertEqual(
            judge_analysis(_analysis(Answer.NO, known=()), allow_unknown=False),
            Result.failed("no static analyzer runs"),
        )


_CHECKERS = tuple(
    KnownTool(name=name, can={Strictness.CHECKS: name, Strictness.STRICT: f"{name} --strict"}) for name in ("a", "b")
)
_RUN_A_CHECKER = "consider running a type checker in CI: a or b"


class TypeCheckingResultTests(unittest.TestCase):
    def answer(self, answer: Answer, **fields: Any) -> ToolAnswer:
        return ToolAnswer(
            aspect=TYPE_CHECK, language="Python", level=Strictness.CHECKS, answer=answer, known=_CHECKERS, **fields
        )

    def test_an_answer_not_known_is_settled_first(self) -> None:
        unread = self.answer(Answer.UNKNOWN, unknowns=("u",))
        self.assertEqual(
            judge_type_checking(unread, allow_unknown=False),
            unknown("whether CI runs a type checker", ("u",), _RUN_A_CHECKER),
        )
        self.assertEqual(
            judge_type_checking(unread, allow_unknown=True), Result.failed("no type checker runs", _RUN_A_CHECKER)
        )

    def test_each_strict_checker_is_named(self) -> None:
        runs = tuple(Ran(name=name, levels=frozenset(Strictness)) for name in ("a", "b"))
        self.assertEqual(
            judge_type_checking(self.answer(Answer.YES, runs=runs), allow_unknown=False),
            Result.passed("a and b run; strict mode bonus: a, b"),
        )


_LIMITERS = (KnownTool(name="lizard", can={"limits": "lizard -L 50"}),)


class LimitsUnknownTests(unittest.TestCase):
    def test_an_answer_not_known_is_settled_first(self) -> None:
        unread = ToolAnswer(
            aspect="limits", language="C", level="limits", answer=Answer.UNKNOWN, unknowns=("u",), known=_LIMITERS
        )
        hint = "consider running in CI: lizard -L 50"
        self.assertEqual(
            judge_limits(unread, allow_unknown=False), unknown("whether CI limits function length", ("u",), hint)
        )
        self.assertEqual(
            judge_limits(unread, allow_unknown=True), Result.failed("function length is never limited", hint)
        )


def _providers(*linters: tuple[str, ...]) -> tuple[ProviderLinting, ...]:
    return tuple(
        ProviderLinting(provider=f"P{index}", linters=found, lintable=True, hint=f"lint P{index}")
        for index, found in enumerate(linters)
    )


class CiLintResultTests(unittest.TestCase):
    def test_an_unknown_answer_says_how_to_lint_the_providers_not_linted(self) -> None:
        unread = CiLintAnswer(answer=Answer.UNKNOWN, providers=_providers((), ("x",)), unknowns=("u",))
        self.assertEqual(
            judge_ci_lint(unread, allow_unknown=False),
            unknown("whether CI lints its configuration", ("u",), "lint P0"),
        )

    def test_each_provider_is_named(self) -> None:
        self.assertEqual(
            judge_ci_lint(CiLintAnswer(answer=Answer.NO, providers=_providers((), ())), allow_unknown=False),
            Result.failed("CI does not lint its P0, P1 configuration", "lint P0", "lint P1"),
        )
        linted = CiLintAnswer(answer=Answer.YES, providers=_providers(("x",), ("y", "z")))
        self.assertEqual(
            judge_ci_lint(linted, allow_unknown=False), Result.passed("CI lints its configuration (P0: x; P1: y, z)")
        )


_RUNNERS = (KnownTool(name="pytest", can={"runs": "pytest"}, describe="test_*.py files"),)


class TestsResultTests(unittest.TestCase):
    def answer(self, answer: Answer, **fields: Any) -> ToolAnswer:
        return ToolAnswer(aspect="test", language="Python", level="runs", answer=answer, known=_RUNNERS, **fields)

    def test_tests_not_known_to_exist_are_unknown(self) -> None:
        unread = self.answer(Answer.NO, unknown_definitions=("u",))
        self.assertEqual(
            judge_tests(unread, allow_unknown=False),
            unknown("whether there are tests", ("u",), "add tests (test_*.py files), and run them in CI with pytest"),
        )

    def test_tests_found_but_not_known_to_run_fail_when_unknowns_are_allowed(self) -> None:
        found = self.answer(Answer.UNKNOWN, defined=(("pytest", ("test_a.py",)),), unknowns=("u",))
        self.assertEqual(
            judge_tests(found, allow_unknown=True),
            Result.failed("test_*.py files: 1 file, but no CI configuration runs pytest", "run them in CI with pytest"),
        )


class ReusedResultTests(unittest.TestCase):
    def test_an_answer_not_known_or_impossible_is_settled_first(self) -> None:
        nothing = Configured(updaters=(), empty=(), unknowns=())
        unread = ReusedAnswer(language="GitHub Actions", answer=Answer.UNKNOWN, configured=nothing)
        self.assertEqual(
            judge_reused(unread, allow_unknown=False),
            unknown("whether the GitHub Actions references are updated", ()),
        )
        impossible = replace(unread, answer=Answer.IMPOSSIBLE)
        self.assertEqual(judge_reused(impossible, allow_unknown=False), Result.skipped(""))


if __name__ == "__main__":
    unittest.main()
