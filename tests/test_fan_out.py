"""Facts stay proportionate to the project. One suite reached from many places is expanded once, not once per place
(redis: four Make targets each running the whole test suite gave 39,000 local runs, and the HTML report ran out of
memory); a condition with many alternatives is counted, not written out (redis: 110 KB on each command)."""

from __future__ import annotations

import unittest

from emptyproof.facts import Command
from emptyproof.facts.conditions import both, either, requiring
from emptyproof.facts.expansion import requirements
from emptyproof.facts.local import LocalRun
from tests.support import github_job, make_context, temp_project

_SUITE = 50  # commands in the suite
_TARGETS = ("test", "check", "test-unit", "test-cluster", "test-modules", "test-sentinel")


def _files(*ci: str) -> dict[str, str]:
    suite = "".join(f"./src/runner --case {n}\n" for n in range(_SUITE))
    makefile = "".join(f"{target}:\n\tsh tests/suite.sh\n" for target in _TARGETS)
    return {"src/a.c": "", "tests/suite.sh": suite, "Makefile": makefile, **github_job("ubuntu-latest", *ci)}


def _counts(files: dict[str, str]) -> tuple[int, int]:
    with temp_project(files) as root:
        facts = make_context(root).facts
    return len(facts.of(Command)), len(facts.of(LocalRun))


class FanOutTests(unittest.TestCase):
    def test_a_suite_ci_runs_adds_no_local_runs(self) -> None:
        commands, local = _counts(_files("sh tests/suite.sh"))
        self.assertGreaterEqual(commands, _SUITE)  # the suite is expanded
        self.assertLessEqual(local, len(_TARGETS))  # only the targets themselves

    def test_a_suite_only_local_targets_run_is_expanded_once(self) -> None:
        _, local = _counts(_files("true"))
        self.assertGreaterEqual(local, _SUITE)
        self.assertLessEqual(local, _SUITE + 2 * len(_TARGETS))


class WrittenConditionTests(unittest.TestCase):
    def test_a_few_alternatives_are_written_and_many_are_counted(self) -> None:
        self.assertEqual(requirements(either(requiring("A"), requiring("B"))), "A or B")
        many = both(*(either(requiring(f"X{n}"), requiring(f"Y{n}")) for n in range(3)))
        self.assertEqual(requirements(many), "X0 and X1 and X2 (or 7 other combinations of these conditions)")


if __name__ == "__main__":
    unittest.main()
