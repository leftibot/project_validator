"""The practice policies' words: what each says, where, and how to meet it."""

from __future__ import annotations

import unittest
from dataclasses import replace

from project_validator.core import Detail, Status
from project_validator.facts.practices import Practice, Wording
from project_validator.policy import unknown
from project_validator.policy.practices import _lacked, judge_settings, judge_warnings
from project_validator.questions import Answer
from project_validator.questions.practices import Compiled, PracticeAnswer

FLAGS = Practice(
    name="flags", languages=frozenset({"C"}), requirements=lambda _facts, _compiler: (), words=Wording(kind="flags")
)
NONE_FOUND = (Compiled(compiler=None, found=(), missing=("-Wall", "-Wextra")),)
UNREAD = ("ci.yml: not read",)


def _answer(practice: Practice = FLAGS, **fields: object) -> PracticeAnswer:
    given: dict[str, object] = {"unit": ".", "answer": Answer.NO, "compiled": NONE_FOUND, **fields}
    # The test passes fields of any type.
    return PracticeAnswer(language="C", practice=practice, **given)  # type: ignore[arg-type]


class WarningsTests(unittest.TestCase):
    def test_a_setting_lacked_in_one_file_links_it_and_in_several_none(self) -> None:
        """#965: the detail is about its file when there is only one."""
        place = Detail("a.pm", file="a.pm", line=None)
        one, both = _lacked("-Wall", (place,), lowered=False), _lacked("-Wall", (place, "b.pm"), lowered=True)
        self.assertEqual((one, getattr(one, "file", None)), ("-Wall: missing in a.pm", "a.pm"))
        self.assertEqual((both, getattr(both, "file", None)), ("-Wall: lowered in a.pm, b.pm", None))

    def test_an_unknown_hints_at_the_flags_to_enable(self) -> None:
        found = judge_warnings(_answer(answer=Answer.UNKNOWN, unknowns=UNREAD), allow_unknown=False)
        self.assertEqual(found, unknown("whether the strict flags are enabled", UNREAD, "enable -Wall, -Wextra"))

    def test_flags_that_reach_none_of_a_unit_name_the_unit(self) -> None:
        found = judge_warnings(_answer(unit="lib", unreached=("-Wall in CMakeLists.txt",)), allow_unknown=False)
        self.assertEqual(found.message, "no flags reach the C files in lib")
        here = judge_warnings(_answer(unreached=("-Wall in CMakeLists.txt",)), allow_unknown=False)
        self.assertEqual(here.message, "no flags reach the C files here")

    def test_a_warning_keeps_the_answer_s_notes(self) -> None:
        some = (Compiled(compiler=None, found=(("-Wall", ("CMakeLists.txt",)),), missing=("-Wextra",)),)
        found = judge_warnings(_answer(compiled=some, notes=("a note",)), allow_unknown=False)
        self.assertEqual((found.status, found.notes), (Status.WARN, ("a note",)))


class SettingsTests(unittest.TestCase):
    HINTED = replace(FLAGS, words=Wording(kind="flags", hint="add them"))

    def test_an_unknown_asks_whether_they_are_enabled_or_kept_out(self) -> None:
        enabled = judge_settings(_answer(self.HINTED, answer=Answer.UNKNOWN, unknowns=UNREAD), allow_unknown=False)
        self.assertEqual(enabled, unknown("whether the flags are enabled", UNREAD, "add them"))
        forbidding = replace(self.HINTED, forbids=True)
        kept = judge_settings(_answer(forbidding, answer=Answer.UNKNOWN, unknowns=UNREAD), allow_unknown=False)
        self.assertEqual(kept, unknown("whether flags are kept", UNREAD, "add them"))

    def test_allowing_unknowns_passes_only_a_forbidding_practice_with_nothing_found(self) -> None:
        self.assertIs(judge_settings(_answer(self.HINTED), allow_unknown=True).status, Status.FAIL)


if __name__ == "__main__":
    unittest.main()
