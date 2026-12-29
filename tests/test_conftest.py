"""tests/conftest.py: `pytest -x` (as mutmut runs) stops a test at its first failing subtest.

Each test starts from the package state collection left."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent

MATRIX_TEST = """
import unittest


class Matrix(unittest.TestCase):
    def test_every_layout(self) -> None:
        for layout in range(4):
            with self.subTest(layout=layout):
                print(f"layout {layout}", flush=True)
                self.assertNotEqual(layout, 1)
"""

# Two tests in the order written: the first fills caches and grows the conditions diagram, the second finds neither.
STATE_TEST = """
import unittest

from emptyproof import policy_tables
from emptyproof.facts import conditions


class State(unittest.TestCase):
    def test_1_fills(self) -> None:
        policy_tables.load("limits")
        conditions.extend("compilers", "zcc-for-a-test")
        conditions.requiring("WRITTEN_BY_THE_FIRST_TEST")

    def test_2_finds(self) -> None:
        print(f"cached {policy_tables.load.cache_info().currsize}", flush=True)
        print(f"compilers {'zcc-for-a-test' in conditions.DIMENSIONS['compilers']}", flush=True)
        print(f"requirements {list(conditions._DIAGRAM.requirements)}", flush=True)
"""

# Records each package function run between one test's end and the next's start (the setup).
SETUP_TEST = """
import sys
import unittest

ran = []


def record(frame, event, argument):
    if event == "call" and "/emptyproof/" in frame.f_code.co_filename.replace("\\\\", "/"):
        ran.append(frame.f_code.co_qualname)


class Setup(unittest.TestCase):
    def test_1_records(self) -> None:
        sys.setprofile(record)

    def test_2_reports(self) -> None:
        sys.setprofile(None)
        print(f"ran {sorted(set(ran))}", flush=True)
"""


def _environment() -> dict[str, str]:
    """This environment without `MUTANT_UNDER_TEST`, which would make the package look for mutmut's settings."""
    environment = {name: value for name, value in os.environ.items() if name != "MUTANT_UNDER_TEST"}
    return {**environment, "PYTHONPATH": str(ROOT)}


def _run_pytest(test: str, *options: str) -> subprocess.CompletedProcess[str]:
    """pytest, with tests/conftest.py and the package, run on a test module of its own."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        shutil.copyfile(Path(__file__).with_name("conftest.py"), root / "conftest.py")
        (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (root / "test_module.py").write_text(test, encoding="utf-8")
        command = [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider", "-p", "no:randomly", *options]
        return subprocess.run(  # noqa: S603 - this interpreter running pytest
            command, cwd=root, capture_output=True, text=True, check=False, env=_environment()
        )


@unittest.skipUnless(importlib.util.find_spec("pytest"), "only pytest reads tests/conftest.py")
class ExitFirstTests(unittest.TestCase):
    def layouts_run(self, *options: str) -> list[str]:
        completed = _run_pytest(MATRIX_TEST, *options)
        self.assertEqual(completed.returncode, 1, completed.stdout)
        # pytest prints each subtest's progress letter where the next subtest's output starts.
        return re.findall(r"layout \d", completed.stdout)

    def test_exit_first_stops_a_test_at_its_first_failing_subtest(self) -> None:
        # A killed mutant would otherwise pay for every remaining layout of the whole-matrix tests.
        self.assertEqual(self.layouts_run("-x"), ["layout 0", "layout 1"])

    def test_without_it_every_subtest_runs(self) -> None:
        self.assertEqual(self.layouts_run(), ["layout 0", "layout 1", "layout 2", "layout 3"])


@unittest.skipUnless(importlib.util.find_spec("pytest"), "only pytest reads tests/conftest.py")
class FreshStateTests(unittest.TestCase):
    def test_a_test_finds_nothing_an_earlier_one_computed(self) -> None:
        completed = _run_pytest(STATE_TEST)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        found = dict(re.findall(r"(cached|compilers|requirements) (.*)", completed.stdout))
        self.assertEqual(
            (found["cached"], found["compilers"], found["requirements"]), ("0", "False", "[]"), completed.stdout
        )

    def test_it_runs_none_of_the_package(self) -> None:
        """mutmut credits a test with every function run during it, setup included, so fixtures must run none."""
        completed = _run_pytest(SETUP_TEST)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(re.findall(r"ran (.*)", completed.stdout), ["[]"], completed.stdout)
