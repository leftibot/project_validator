"""Practices: how requirements are matched in what CI runs."""

from __future__ import annotations

import re
import unittest

from project_validator.core import Result
from project_validator.facts import Command, Facts, Origin
from project_validator.facts.practices import Practice, Texts, Wording, always, required, run_reaches
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.tools import ToolRun
from project_validator.policy.practices import judge_any_one
from project_validator.questions import Answer
from project_validator.questions.practices import Compiled, PracticeAnswer
from project_validator.text import pattern


class RunReachesTests(unittest.TestCase):
    def test_a_run_reaches_its_unit_s_files_or_covers_a_unit_without_any(self) -> None:
        """A run in lib/src covers the unit lib (its owner): so it reaches lib's C file, and its C++, of no file."""
        lib = Unit(origin=Origin(path="lib"), build_systems=(), languages=frozenset({"C"}))
        source = SourceFile(origin=Origin(path="lib/src/a.c"), language="C", lines=10)
        run = ToolRun(origin=Origin(path="ci.yml"), job="j", tool="t", languages=frozenset({"C"}), scope=("lib/src",))
        named = ToolRun(origin=run.origin, job="j", tool="t", languages=run.languages, paths=("lib/src/b.c",))
        facts = Facts([lib, source])
        self.assertEqual(
            (run_reaches(run, ("C", "lib"), facts), run_reaches(named, ("C", "lib"), facts)), (True, False)
        )
        self.assertTrue(run_reaches(named, ("C++", "lib"), facts))
        # The root unit is not lib's: the run covers none of it.
        self.assertFalse(run_reaches(run, ("C", "."), facts))


class RequirementTests(unittest.TestCase):
    def test_a_requirement_may_meet_only_the_core(self) -> None:
        """Built in the test, so the mutants of `required` that run at import are tried here too (#907)."""
        core = required(pattern("standard", r"\bstandard\b"), in_files=False, core_only=True)
        self.assertEqual((core.core_only, required(pattern("x", r"x")).core_only), (True, False))


class WordingTests(unittest.TestCase):
    def test_the_policy_words_its_findings_as_the_practice_says(self) -> None:
        """A practice whose wording the policy's sentences do not fit replaces them."""
        standard = required(pattern("-std=f2018", r"-std=f2018"))
        words = Wording(
            kind="Fortran standard settings",
            hint="compile to a standard",
            passed="Fortran is compiled to a standard, with {found}",
            failed="Fortran is never compiled to a standard",
            question="whether Fortran is compiled to a standard",
        )
        practice = Practice(name="x", languages=frozenset({"Fortran"}), requirements=always(standard), words=words)

        def answer(verdict: Answer, found: tuple[tuple[str, tuple[str, ...]], ...]) -> PracticeAnswer:
            compiled = Compiled(compiler=None, found=found, missing=() if found else ("-std=f2018",))
            return PracticeAnswer(language="Fortran", unit=".", practice=practice, answer=verdict, compiled=(compiled,))

        met = answer(Answer.YES, (("-std=f2018", ("CI (ci.yml)",)),))
        self.assertEqual(
            judge_any_one(met, allow_unknown=False), Result.passed("Fortran is compiled to a standard, with -std=f2018")
        )
        self.assertEqual(
            judge_any_one(answer(Answer.NO, ()), allow_unknown=False),
            Result.failed("Fortran is never compiled to a standard", "compile to a standard"),
        )
        self.assertIn(
            "whether Fortran is compiled to a standard is unknown",
            judge_any_one(answer(Answer.UNKNOWN, ()), allow_unknown=False).message,
        )


def _command(line: str) -> Command:
    return Command(origin=Origin(path="ci.yml"), job="build", argv=tuple(line.split()), line=line)


class TextsTests(unittest.TestCase):
    def test_hints_narrow_what_is_searched_for_each_requirement(self) -> None:
        """Requirements sharing a pattern but with different hints each get their own matches, whichever asks first."""
        cmake, fpm = _command("cmake -DWERROR=ON"), _command("fpm build --flag -DWERROR")
        texts = Texts(found=((cmake, cmake.line), (fpm, fpm.line)))
        pattern = re.compile("WERROR")
        self.assertEqual(texts.matching(pattern, hints=("cmake",)), (cmake,))
        self.assertEqual(texts.matching(pattern, hints=("fpm",)), (fpm,))
        self.assertEqual(texts.matching(pattern), (cmake, fpm))

    def test_patterns_with_the_same_text_but_other_flags_are_matched_apart(self) -> None:
        upper, lower = _command("make WERROR=1"), _command("make werror=1")
        texts = Texts(found=((upper, upper.line), (lower, lower.line)))
        self.assertEqual(texts.matching(re.compile("WERROR")), (upper,))
        self.assertEqual(texts.matching(re.compile("WERROR", re.IGNORECASE)), (upper, lower))


class WithoutProgramTests(unittest.TestCase):
    def test_a_practice_is_skipped_when_no_setting_finds_a_program(self) -> None:
        from project_validator.facts import Facts, Origin, Setting
        from project_validator.facts.practices import without_program

        skipped = without_program("programs", "none is built")
        found = Setting(origin=Origin(path="build.zig"), tool="programs", key="app", value="")
        other = Setting(origin=Origin(path="build.zig"), tool="other", key="app", value="")
        self.assertEqual(
            [skipped(Facts(facts)) for facts in ([], [other], [found])],
            ["none is built; a library has no binary", "none is built; a library has no binary", None],
        )
