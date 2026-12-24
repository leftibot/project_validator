"""Files a check skips (docs/rules.md section 4; `policy/skipped_files.toml`; #879): declarations hold nothing that
executes, so `coverage` and `sanitizers` leave them out, naming them; type tests count as their tests."""

from __future__ import annotations

import unittest

from project_validator.checks.coverage import coverage
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.core import Check, Result, Status
from project_validator.facts import Facts, Origin
from project_validator.facts.testing import EmptyTests, TestFile, tests_of
from project_validator.questions.reach import product_files, skipped_kind, skips
from project_validator.runner import run_check
from tests.support import PUSH_TO_MAIN, github_job, make_context, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'p'\n", "p/__init__.py": "x = 1\ny = 2\n"}
STUB = {"p/__init__.pyi": "x: int\ny: int\nz: int\n"}
PYTHON_TEST = {"tests/test_p.py": "def test_x():\n    assert True\n"}
TYPES = {
    "package.json": '{"name": "t", "types": "index.d.ts"}',
    "index.d.ts": "export declare function f(): void;\n",
}
TYPE_TEST = {"index.test-d.ts": "import {expectType} from 'tsd';\n"}
GATED = "pytest --cov=p --cov-branch --cov-fail-under=90"


def _run(selected: Check, files: dict[str, str], *steps: str) -> Result:
    with temp_project({**files, **github_job("ubuntu-latest", *steps)}) as root:
        return run_check(selected, make_context(root))


class SkippedKindTests(unittest.TestCase):
    def test_declarations_are_a_kind_coverage_and_sanitizers_skip(self) -> None:
        for path in ("index.d.ts", "src/a.d.mts", "lib/b.d.cts", "p/__init__.pyi"):
            with self.subTest(path=path):
                self.assertEqual(skipped_kind(path), "declaration")
        for path in ("index.ts", "a.py", "d.ts", "types.d.ts.map"):
            with self.subTest(path=path):
                self.assertEqual(skipped_kind(path), "")
        self.assertEqual((skips("coverage"), skips("sanitizers")), ({"declaration"}, frozenset()))
        self.assertEqual((skips("static-analysis"), skips(None)), (frozenset(), frozenset()))

    def test_only_the_asking_check_leaves_them_out(self) -> None:
        with temp_project({**PYTHON, **STUB}) as root:
            facts = make_context(root).facts

            def paths(check: str | None) -> list[str]:
                return sorted(source.path for source in product_files("Python", ".", facts, check))

            self.assertEqual(paths("coverage"), ["p/__init__.py"])
            self.assertEqual(paths("static-analysis"), ["p/__init__.py", "p/__init__.pyi"])
            self.assertEqual(paths(None), ["p/__init__.py", "p/__init__.pyi"])


class TestsOfTests(unittest.TestCase):
    def test_tests_are_the_files_of_their_kinds(self) -> None:
        # Called here, not only at import, so that its mutants are tested.
        found = Facts(
            (
                TestFile(origin=Origin(path="a.test-d.ts"), language="TypeScript", kind="a"),
                TestFile(origin=Origin(path="b.ts"), language="TypeScript", kind="c"),
                EmptyTests(origin=Origin(path="e.ts"), language="TypeScript", kind="b"),
                EmptyTests(origin=Origin(path="f.ts"), language="TypeScript", kind="c"),
            )
        )
        definition = tests_of("a", "b", own_runs=True)
        self.assertEqual(
            (
                definition.describe,
                definition.kinds,
                definition.default,
                definition.from_test_units,
                definition.own_runs,
            ),
            ("a or b", ("a", "b"), False, True, True),
        )
        self.assertEqual(list(definition.found(found)), ["a.test-d.ts"])
        self.assertEqual(list(definition.placeholders(found)), [("e.ts", "e.ts: its tests have empty bodies")])
        self.assertFalse(tests_of("a").own_runs)


class CoverageTests(unittest.TestCase):
    def test_a_unit_of_declarations_only_is_not_asked(self) -> None:
        result = _run(coverage, TYPES, "npm test")
        self.assertEqual(
            result, Result.skipped("declarations hold nothing that executes: index.d.ts (1 line) not asked")
        )

    def test_a_unit_of_declarations_only_is_skipped_beside_units_judged(self) -> None:
        files = {
            "a-types/package.json": '{"name": "a"}',
            "a-types/index.d.ts": "export declare function f(): void;\n",
            "b/package.json": '{"name": "b"}',
            "b/index.ts": "export function f(): void {}\n",
        }
        result = _run(coverage, files, "npm test")
        self.assertEqual(
            {place.unit: place.result.status for place in result.places}, {"a-types": Status.SKIP, "b": Status.FAIL}
        )

    def test_declarations_beside_code_are_named_and_left_out_of_its_reach(self) -> None:
        # Outside what --cov=p measures: missed, but for the skip.
        result = _run(coverage, {**PYTHON, "stubs/p.pyi": STUB["p/__init__.pyi"], **PYTHON_TEST}, GATED)
        self.assertIs(result.status, Status.PASS)
        self.assertIn("declarations hold nothing that executes: stubs/p.pyi (3 lines) not asked", result.details)

    def test_declarations_are_left_out_of_what_runs_after_merge_reach(self) -> None:
        files = {**PYTHON, "stubs/p.pyi": STUB["p/__init__.pyi"], **PYTHON_TEST}
        with temp_project({**files, **github_job("ubuntu-latest", GATED, on=PUSH_TO_MAIN)}) as root:
            result = run_check(coverage, make_context(root))
        self.assertEqual((result.status, result.message), (Status.WARN, "pytest-cov runs only after merge"))
        self.assertEqual(result.details[-1], "declarations hold nothing that executes: stubs/p.pyi (3 lines) not asked")

    def test_other_checks_judge_declarations(self) -> None:
        result = _run(static_analysis, TYPES, "npm test")
        self.assertIs(result.status, Status.FAIL)
        self.assertFalse(any("declarations" in detail for detail in result.details), result.details)


class TypeTestTests(unittest.TestCase):
    def test_type_tests_count_as_the_tests_of_declarations(self) -> None:
        cases = (
            ({**TYPES, **TYPE_TEST}, "npx tsd", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx vitest --typecheck", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx lab -Y", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx lab --types", Status.PASS),
            ({**TYPES, **TYPE_TEST}, "npx jest -Y", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "echo hi", Status.FAIL),
            # Only a type test runner runs type tests.
            ({**TYPES, **TYPE_TEST}, "npx jest", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "npx mocha", Status.FAIL),
            ({**TYPES, **TYPE_TEST}, "npx lab", Status.FAIL),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "python -m mypy.stubtest p", Status.PASS),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "stubtest p", Status.PASS),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "echo hi", Status.FAIL),
            ({"pyproject.toml": "[project]\nname = 'p'\n", **STUB}, "pytest", Status.FAIL),
            ({**PYTHON, **STUB}, "pytest", Status.FAIL),
        )
        for files, step, status in cases:
            with self.subTest(step=step, files=sorted(files)):
                self.assertIs(_run(tests_run, files, step).status, status)

    def test_other_tests_count_whether_or_not_their_runner_runs(self) -> None:
        result = _run(tests_run, {**PYTHON, **PYTHON_TEST}, "echo hi")
        self.assertTrue(result.message.startswith("test_*.py"), result.message)

    def test_declarations_beside_tested_code_need_no_tests_of_their_own(self) -> None:
        self.assertIs(_run(tests_run, {**PYTHON, **STUB, **PYTHON_TEST}, "pytest").status, Status.PASS)


if __name__ == "__main__":
    unittest.main()
