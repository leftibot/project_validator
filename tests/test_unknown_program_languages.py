"""An unknown program given only source files can only check those files' languages (ground-truth rule 14): FTXUI's
`${{ matrix.cxx }} -std=c++17 a.cpp -o a` hid its Python formatting."""

from __future__ import annotations

import json
import unittest

from project_validator.facts import Unknown
from project_validator.facts.expansion import _given_languages
from tests.support import GITHUB_WORKFLOW, project_facts


def _unknowns(run: str) -> list[Unknown]:
    """`run` in a job whose matrix another job's output gives (FTXUI's amalgamate.yaml), so `matrix.*` is unknown."""
    job = {
        "runs-on": "ubuntu-latest",
        "strategy": {"matrix": "${{ fromJSON(needs.select.outputs.matrix) }}"},
        "steps": [{"run": run}],
    }
    workflow = {"on": "pull_request", "jobs": {"build": job}}
    found = project_facts({"test.cpp": "int main() {}\n", GITHUB_WORKFLOW: json.dumps(workflow)}).of(Unknown)
    return [unknown for unknown in found if "its program is the expression" in unknown.reason]


class GivenLanguagesTests(unittest.TestCase):
    def test_source_files_bound_what_it_hides(self) -> None:
        [unknown] = _unknowns("${{ matrix.cxx }} -std=c++17 test.cpp ftxui.cpp -I. -o test -pthread")
        self.assertEqual(unknown.languages, frozenset({"C++"}))

    def test_an_expression_after_a_folder_is_the_program_and_one_before_is_not(self) -> None:
        [unknown] = _unknowns("/opt/bin/${{ matrix.cxx }} test.cpp")
        self.assertEqual(unknown.subject, "the command '/opt/bin/${{ matrix.cxx }} test.cpp'")
        self.assertEqual(_unknowns("${{ matrix.root }}/bin/clang-tidy test.cpp"), [])

    def test_a_folder_no_files_or_an_unknown_file_leave_it_to_the_job(self) -> None:
        """Then the job's languages contain it, as before (`containment.contain`)."""
        for words in (["src/"], ["check"], ["a.cpp", "notes.unknownext"]):
            with self.subTest(words=words):
                self.assertEqual(_given_languages(words), frozenset())
        # An option is no file, whatever it holds.
        self.assertEqual(_given_languages(["-fopt.unknownext", "a.cpp"]), frozenset({"C++"}))


if __name__ == "__main__":
    unittest.main()
