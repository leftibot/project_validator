from __future__ import annotations

import ast
import json
import tomllib
import unittest
from pathlib import Path
from typing import Any, TypeGuard, cast

from emptyproof import yaml_support

ROOT = Path(__file__).parent.parent


QUALITY_GATES = {
    "lint": "ruff check",
    "formatting": "ruff format --check",
    "typing": "mypy",
    "copy-paste-detection": "jscpd",
    "function-limits": "lizard --length",
}


# The clocks a test could time its work with.
CLOCKS = frozenset({"perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns", "time", "time_ns"})


def _reads_a_clock(node: ast.AST) -> TypeGuard[ast.Attribute | ast.ImportFrom]:
    """Whether `node` reads a `time` clock, as `time.perf_counter()` or an imported `monotonic`."""
    if isinstance(node, ast.Attribute):
        return isinstance(node.value, ast.Name) and node.value.id == "time" and node.attr in CLOCKS
    if isinstance(node, ast.ImportFrom):
        return node.module == "time" and any(alias.name in CLOCKS for alias in node.names)
    return False


def _clocks_read(path: Path) -> list[int]:
    """The lines of `path` that read a clock."""
    return sorted(node.lineno for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if _reads_a_clock(node))


def _job(name: str) -> dict[str, Any]:
    workflow = cast(dict[str, Any], yaml_support.load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")))
    return cast(dict[str, Any], workflow["jobs"][name])


def _commands(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


class QualityGateTests(unittest.TestCase):
    def test_each_quality_gate_is_its_own_single_platform_job(self) -> None:
        for name, command in QUALITY_GATES.items():
            with self.subTest(job=name):
                job = _job(name)
                self.assertEqual(job["runs-on"], "ubuntu-latest")
                self.assertIn(command, _commands(job))

    def test_copy_paste_detection_fails_on_any_clone(self) -> None:
        config = json.loads((ROOT / ".jscpd.json").read_text(encoding="utf-8"))
        self.assertEqual(config["threshold"], 0)

    def test_type_checking_is_strict(self) -> None:
        settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertTrue(settings["tool"]["mypy"]["strict"])

    def test_no_test_times_its_work(self) -> None:
        """No test times itself: a time budget is flaky; bound the work with `tests.support.calls` instead (#541)."""
        tests = ROOT / "tests"
        timed = {
            str(path.relative_to(ROOT)): lines
            for path in sorted(tests.rglob("*.py"))
            if (tests / "fixtures") not in path.parents and (lines := _clocks_read(path))
        }
        self.assertEqual(timed, {}, "count the work with tests.support.calls instead of timing it")
