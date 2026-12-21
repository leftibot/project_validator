from __future__ import annotations

import unittest

from project_validator.core import Result, Status
from project_validator.facts.fuzzing import FUZZ, RUNS
from project_validator.policy import unknown
from project_validator.policy.fuzzing import KEEP, judge_fuzzing
from project_validator.questions import Answer
from project_validator.questions.fuzz_corpus import Corpus
from project_validator.questions.fuzzing import FuzzAnswer
from project_validator.questions.tooling import KnownTool, Ran, ToolAnswer

UNREAD = "some of what it runs could not be read"


def _answer(tool_answer: Answer, *, unknown_definitions: tuple[str, ...] = ()) -> FuzzAnswer:
    tools = ToolAnswer(
        aspect=FUZZ,
        language="Python",
        level=RUNS,
        answer=tool_answer,
        unknown_definitions=unknown_definitions,
    )
    return FuzzAnswer(tools=tools, property_files=(), other_runs=())


class JudgeFuzzingTests(unittest.TestCase):
    def test_a_language_no_fuzzer_runs_is_skipped(self) -> None:
        result = judge_fuzzing(_answer(Answer.IMPOSSIBLE), allow_unknown=False)
        self.assertEqual(result, Result.skipped("no known fuzzer runs Python"))

    def test_unreadable_definitions_with_no_targets_are_an_error(self) -> None:
        result = judge_fuzzing(_answer(Answer.NO, unknown_definitions=(UNREAD,)), allow_unknown=False)
        self.assertEqual(result, unknown("whether there are fuzz targets", (UNREAD,)))

    def test_no_targets_hints_at_what_each_known_fuzzer_runs(self) -> None:
        tools = ToolAnswer(
            aspect=FUZZ,
            language="Python",
            level=RUNS,
            answer=Answer.NO,
            known=(KnownTool(name="atheris", can={RUNS: "an atheris target"}),),
        )
        result = judge_fuzzing(FuzzAnswer(tools=tools, property_files=(), other_runs=()), allow_unknown=False)
        self.assertEqual(result.details, ("consider adding an atheris target",))

    def test_allowing_unknown_falls_through_to_the_no_targets_outcome(self) -> None:
        result = judge_fuzzing(_answer(Answer.NO, unknown_definitions=(UNREAD,)), allow_unknown=True)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "no fuzz targets found")


class JudgeFuzzTargetsTests(unittest.TestCase):
    """Fuzz targets CI does not run, or may run in a step that could not be read."""

    def _targets(self, tool_answer: Answer, *unknowns: str) -> FuzzAnswer:
        tools = ToolAnswer(
            aspect=FUZZ,
            language="Python",
            level=RUNS,
            answer=tool_answer,
            defined=(("atheris", ("fuzz/f.py",)),),
            known=(KnownTool(name="atheris", can={RUNS: "an atheris target"}),),
            unknowns=unknowns,
        )
        return FuzzAnswer(tools=tools, property_files=(), other_runs=())

    def test_targets_ci_never_runs_fail_saying_how_to_run_them(self) -> None:
        self.assertEqual(
            judge_fuzzing(self._targets(Answer.NO), allow_unknown=False),
            Result.failed(
                "fuzz targets in 1 file, but no CI configuration runs an atheris target", "run an atheris target in CI"
            ),
        )

    def test_targets_an_unread_step_may_run_are_an_error_saying_how_to_run_them(self) -> None:
        answer = self._targets(Answer.UNKNOWN, "the step x")
        self.assertEqual(
            judge_fuzzing(answer, allow_unknown=False),
            unknown("whether CI runs the fuzz targets", ("the step x",), "run an atheris target in CI"),
        )
        self.assertEqual(judge_fuzzing(answer, allow_unknown=True).status, Status.FAIL)


def _run(corpus: Corpus) -> FuzzAnswer:
    """atheris running the fuzz target fuzz/f.py in CI, with `corpus`."""
    tools = ToolAnswer(
        aspect=FUZZ,
        language="Python",
        level=RUNS,
        answer=Answer.YES,
        runs=(Ran(name="atheris", levels=frozenset({RUNS})),),
        defined=(("atheris", ("fuzz/f.py",)),),
    )
    return FuzzAnswer(tools=tools, property_files=(), other_runs=(), corpus=corpus)


RAN = "fuzz targets in 1 file, run by atheris"
TIME = "python fuzz/f.py: 60 seconds"


class JudgeFuzzCorpusTests(unittest.TestCase):
    """The rest: a corpus kept between runs, or continuous fuzzing (#557)."""

    def test_targets_run_from_an_empty_corpus_warn(self) -> None:
        result = judge_fuzzing(_run(Corpus(times=(TIME,))), allow_unknown=False)
        self.assertEqual(
            result,
            Result.warned(
                f"{RAN}, but the corpus starts empty on each run", KEEP, f"fuzzing time of {TIME}", cause="core-only"
            ),
        )

    def test_a_kept_corpus_passes_naming_it(self) -> None:
        result = judge_fuzzing(_run(Corpus(kept=("committed seed corpus corpus",), times=(TIME,))), allow_unknown=False)
        self.assertEqual(result, Result.passed(RAN, "corpus: committed seed corpus corpus", f"fuzzing time of {TIME}"))

    def test_a_service_outside_the_repository_is_unknown_unless_allowed(self) -> None:
        answer = _run(Corpus(unknowns=("whether OSS-Fuzz fuzzes the project",)))
        self.assertEqual(
            judge_fuzzing(answer, allow_unknown=False),
            unknown(
                "whether the fuzz corpus is kept",
                ("whether OSS-Fuzz fuzzes the project",),
                KEEP,
                because="it is outside the repository",
            ),
        )
        self.assertEqual(judge_fuzzing(answer, allow_unknown=True).status, Status.WARN)


if __name__ == "__main__":
    unittest.main()
