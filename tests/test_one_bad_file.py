"""One file out of conformance, or out of every gate's reach, fails: the process that keeps code conforming has a hole
there. The slot keeps the share that conforms (ground-truth rule, 2026-12-08)."""

from __future__ import annotations

import unittest

from project_validator.core import Status
from project_validator.policy.strict_mode import judge_strict_mode
from project_validator.policy.wellformed import judge_wellformed
from project_validator.questions.strict_mode import StrictModeAnswer
from project_validator.questions.wellformed import WellformedAnswer
from tests.checks.test_dependency_updates import NPM, PYTHON, dependabot, run


class OneBadFileTests(unittest.TestCase):
    def test_one_script_without_strict_mode_fails(self) -> None:
        scripts = (("a.sh", ""), ("b.sh", ""), ("c.sh", ""), ("d.sh", "set -u"))
        result = judge_strict_mode(StrictModeAnswer(language="Bash", unit=".", scripts=scripts), allow_unknown=False)
        self.assertEqual((result.status, result.fill), (Status.FAIL, 0.75))

    def test_past_twenty_scripts_without_strict_mode_the_rest_are_counted(self) -> None:
        scripts = tuple((f"{index:02}.sh", "-e") for index in range(22))
        result = judge_strict_mode(StrictModeAnswer(language="Bash", unit=".", scripts=scripts), allow_unknown=False)
        self.assertEqual(result.message, "strict mode is off in all 22 scripts")
        self.assertEqual(result.details[19:21], ("19.sh: lacks -e", "and 2 more"))

    def test_one_data_file_nothing_checks_fails(self) -> None:
        answer = WellformedAnswer(language="JSON", parsed=("a.json", "b.json"), unread={}, read_by={"a.json": "jq"})
        result = judge_wellformed(answer, allow_unknown=False)
        self.assertEqual((result.status, result.fill), (Status.FAIL, 0.5))

    def test_one_manifest_no_updater_covers_fails(self) -> None:
        result = run({**PYTHON, **NPM, **dependabot(("pip", "/"))})
        self.assertEqual(result.status, Status.FAIL)


class EvidenceBeatsConfigurationTests(unittest.TestCase):
    def test_a_broken_file_a_ci_check_let_through_names_the_check(self) -> None:
        answer = WellformedAnswer(language="JSON", problems=("a.json:1:2: bad",), unread={}, checked_by=("check-json",))
        result = judge_wellformed(answer, allow_unknown=False)
        self.assertEqual(result.status, Status.FAIL)
        self.assertTrue(any("check-json" in detail and "not in effect" in detail for detail in result.details))


if __name__ == "__main__":
    unittest.main()
