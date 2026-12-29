from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.checks.copy_paste_detection import copy_paste_detection
from emptyproof.core import Result, Status
from tests.support import FIXTURES, github_steps, make_context, temp_project

CPP = {"CMakeLists.txt": "project(app CXX)\nadd_executable(app src/main.cpp)\n", "src/main.cpp": "int main() {}\n"}


def _run(files: Mapping[str, str]) -> Result:
    with temp_project({**CPP, **files}) as root:
        return copy_paste_detection.run(make_context(root))


class CopyPasteDetectionTests(unittest.TestCase):
    def test_applies_to_the_languages_its_tools_read(self) -> None:
        self.assertLessEqual({"C++", "Java", "Python", "Shell"}, copy_paste_detection.languages)
        self.assertNotIn("Zig", copy_paste_detection.languages)

    def test_fails_without_ci(self) -> None:
        result = copy_paste_detection.run(make_context(FIXTURES / "bare_cpp"))
        self.assertEqual(result.status, Status.FAIL)

    def test_fails_when_ci_runs_no_copy_paste_detection(self) -> None:
        result = _run(github_steps("run: ctest --test-dir build"))
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("no copy-paste detection", result.message)

    def test_passes_with_pmd_cpd(self) -> None:
        result = copy_paste_detection.run(make_context(FIXTURES / "well_configured_cpp"))
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.message, "CI runs copy-paste detection with PMD CPD")

    def test_detects_known_tools_by_their_command(self) -> None:
        cases = (
            ("run: pmd cpd --language cpp --minimum-tokens 100 --dir src", "PMD CPD"),
            ("run: ./pmd-bin/bin/run.sh cpd --files src --language cpp", "PMD CPD"),
            ("run: java -cp pmd.jar net.sourceforge.pmd.cpd.CPD --files src", "PMD CPD"),
            ("run: npx jscpd --format cpp --threshold 5 src", "jscpd"),
            ("run: duplo -ml 20 files.txt duplicates.txt", "Duplo"),
            ("run: java -jar simian-4.0.0.jar '**/*.cpp'", "Simian"),
            ("run: ccfx d cpp -d src", "CCFinderX"),
        )
        for step, tool in cases:
            with self.subTest(tool=tool, step=step):
                result = _run(github_steps(step))
                self.assertEqual(result.status, Status.PASS)
                self.assertEqual(result.message, f"CI runs copy-paste detection with {tool}")

    def test_a_sonar_scan_is_no_copy_paste_detection(self) -> None:
        """Sonar measures duplication off the repository (#563 not planned): no regex stands in for it."""
        result = _run(github_steps("run: sonar-scanner -Dsonar.projectKey=demo"))
        self.assertEqual(result.status, Status.FAIL)

    def test_lists_every_tool_found(self) -> None:
        result = _run({".gitlab-ci.yml": "cpd:\n  script:\n    - pmd cpd --dir src\n    - jscpd --threshold 5 src\n"})
        self.assertEqual(result.status, Status.PASS)
        self.assertEqual(result.message, "CI runs copy-paste detection with PMD CPD, jscpd")

    def test_similar_words_do_not_count(self) -> None:
        result = _run(github_steps("run: ls cpdfile duplogs"))
        self.assertEqual(result.status, Status.FAIL)

    def test_a_tool_only_named_does_not_count(self) -> None:
        for step in ("run: echo jscpd", "run: duplo-report --help"):
            with self.subTest(step=step):
                self.assertEqual(_run(github_steps(step)).status, Status.FAIL)

    def test_tool_outside_ci_does_not_count(self) -> None:
        result = _run({"CMakeLists.txt": "project(app CXX)\n# pmd cpd --language cpp --dir src\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_a_detector_counts_only_for_the_languages_it_reads(self) -> None:
        """Duplo reads C++, not Python: the Python code has no copy-paste detection."""
        result = _run({**github_steps("run: duplo -ml 20 files.txt out.txt"), "tool.py": "print('hi')\n"})
        self.assertEqual(result.status, Status.FAIL)
        statuses = {place.ecosystem: place.result.status for place in result.places}
        self.assertEqual(statuses, {"C++": Status.PASS, "Python": Status.FAIL})
