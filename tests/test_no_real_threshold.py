"""A threshold past any real value is no threshold (upstream #477); limits are in policy/thresholds.toml.

A function length limit no function reaches (`lizard --length 100000`) and a coverage floor of 0 (`--fail-under=0`)
are in place but not enforced, and the result names the threshold."""

from __future__ import annotations

import unittest

from project_validator import policy_tables
from project_validator.checks.coverage import coverage
from project_validator.checks.function_limits import function_limits
from project_validator.core import Status
from project_validator.facts.tools import ToolRun
from tests.support import checked_with_steps, facts_with_steps, said

PYTHON = {"pyproject.toml": "[project]\nname = 'shop'\n", "src/shop.py": "x = 1\n", "tests/test_shop.py": ""}
RUBY = {"Gemfile": "source 'https://rubygems.org'\n", "lib/shop.rb": "class Shop; end\n"}
SWIFT = {"Package.swift": "// swift-tools-version:5.9\nimport PackageDescription\n", "Sources/Shop/Shop.swift": ""}
KOTLIN = {"build.gradle.kts": 'plugins { kotlin("jvm") }\n', "src/main/kotlin/Shop.kt": "class Shop\n"}
GO = {"go.mod": "module shop\n", "main.go": "package main\n"}
RUST = {"Cargo.toml": "[package]\nname = 'shop'\nversion = '0.1.0'\n", "src/lib.rs": "pub fn shop() {}\n"}
CPP = {"CMakeLists.txt": "project(shop CXX)\nadd_library(shop shop.cpp)\n", "shop.cpp": "int shop() { return 0; }\n"}
JS = {
    "package.json": '{"name": "shop", "scripts": {"test": "vitest run --coverage"}}',
    "src/shop.js": "export const shop = 1\n",
}
_DETEKT = "config/detekt/detekt.yml"
_GOLANGCI = (
    "linters:\n  enable: [funlen]\nlinters-settings:\n  funlen:\n    lines: {lines}\n    statements: {statements}\n"
)
_TIDY = (
    "Checks: 'readability-function-size'\nCheckOptions:\n  readability-function-size.LineThreshold: {lines}\n"
    "  readability-function-size.StatementThreshold: {lines}\n"
)


def _gated(files: dict[str, str], *lines: str) -> bool:
    """Whether some coverage run in the steps gates on a granularity."""
    runs = facts_with_steps(files, *lines).of(ToolRun)
    return any(level.endswith(" gated") for run in runs for level in run.provides.get("coverage", ()))


# (the project, the step, the limit no function reaches, the same with a real limit, why)
LIMITS = (
    (PYTHON, ("lizard --length 100000 src",), "lizard --length 30 src", "--length 100000"),
    (
        {**RUBY, ".rubocop.yml": "Metrics/MethodLength:\n  Max: 100000\n"},
        ("rubocop",),
        {**RUBY, ".rubocop.yml": "Metrics/MethodLength:\n  Max: 30\n"},
        "Metrics/MethodLength.Max: 100000",
    ),
    (
        {**SWIFT, ".swiftlint.yml": "function_body_length: 100000\n"},
        ("swiftlint --strict",),
        {**SWIFT, ".swiftlint.yml": "function_body_length: 40\n"},
        "function_body_length: 100000",
    ),
    (
        {**KOTLIN, _DETEKT: "complexity:\n  LongMethod:\n    threshold: 100000\n"},
        ("./gradlew detekt",),
        {**KOTLIN, _DETEKT: "complexity:\n  LongMethod:\n    threshold: 40\n"},
        "complexity.LongMethod.threshold: 100000",
    ),
    (
        {**GO, ".golangci.yml": _GOLANGCI.format(lines=100000, statements=100000)},
        ("golangci-lint run",),
        {**GO, ".golangci.yml": _GOLANGCI.format(lines=60, statements=100000)},
        "linters-settings.funlen.lines: 100000",
    ),
    (
        {**CPP, ".clang-tidy": _TIDY.format(lines=100000)},
        ("clang-tidy -p build shop.cpp",),
        {**CPP, ".clang-tidy": _TIDY.format(lines=80)},
        "readability-function-size.LineThreshold: 100000",
    ),
)


class FunctionLengthLimitTests(unittest.TestCase):
    def test_a_limit_no_function_reaches_is_not_enforced(self) -> None:
        for files, lines, _, why in LIMITS:
            with self.subTest(why=why):
                result = checked_with_steps(function_limits, files, *lines)
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn("cannot fail it", said(result), result)
                self.assertIn(why, said(result), result)

    def test_a_real_limit_is_enforced(self) -> None:
        for files, lines, real, why in LIMITS:
            with self.subTest(why=why):
                if isinstance(real, str):
                    result = checked_with_steps(function_limits, files, real)
                else:
                    result = checked_with_steps(function_limits, real, *lines)
                self.assertEqual(result.status, Status.PASS, result)

    def test_funlen_limits_while_either_of_its_limits_is_real(self) -> None:
        """funlen fails a function over its lines or its statements: 40 statements by default."""
        files = {
            **GO,
            ".golangci.yml": "linters:\n  enable: [funlen]\nlinters-settings:\n  funlen:\n    lines: 100000\n",
        }
        self.assertEqual(checked_with_steps(function_limits, files, "golangci-lint run").status, Status.PASS)

    def test_the_limit_is_a_policy_table(self) -> None:
        self.assertEqual(policy_tables.load("thresholds")["function_length"]["no_limit_from"], 1000)
        self.assertEqual(checked_with_steps(function_limits, PYTHON, "lizard --length 999 src").status, Status.PASS)
        self.assertEqual(checked_with_steps(function_limits, PYTHON, "lizard --length 1000 src").status, Status.FAIL)


# (the project, the steps, why their threshold fails no run)
FLOORS = (
    (PYTHON, ("coverage run --branch -m pytest", "coverage report --fail-under=0"), "--fail-under=0"),
    (PYTHON, ("pytest --cov --cov-branch --cov-fail-under 0",), "--cov-fail-under=0"),
    (
        {**PYTHON, ".coveragerc": "[run]\nbranch = True\n[report]\nfail_under = 0\n"},
        ("coverage run -m pytest", "coverage report"),
        "report.fail_under: 0",
    ),
    (RUST, ("cargo llvm-cov --branch --no-run --fail-under-lines 0",), "--fail-under-lines=0"),
    (CPP, ("gcovr --branches --fail-under-branch 0",), "--fail-under-branch=0"),
    (
        {
            **JS,
            "vitest.config.ts": "export default { test: { coverage: { thresholds: { lines: 0, branches: 0 } } } }\n",
        },
        ("npm test",),
        "coverage.thresholds",
    ),
    (JS, ("npx c8 --check-coverage --lines 0 --branches 0 npm test",), "--lines=0, --branches=0"),
    (
        {**JS, "jest.config.js": "module.exports = { coverageThreshold: { global: { lines: 0, branches: 0 } } };\n"},
        ("npx jest --coverage",),
        "coverage.thresholds",
    ),
)


class CoverageFloorTests(unittest.TestCase):
    def test_a_floor_of_zero_gates_nothing_and_says_so(self) -> None:
        for files, lines, why in FLOORS:
            with self.subTest(why=why):
                self.assertFalse(_gated(files, *lines))
                result = checked_with_steps(coverage, files, *lines)
                self.assertIn(f"fails no run ({why}", said(result), result)
                # A threshold that fails no run cannot fail CI (#931).
                self.assertEqual(result.causes, ("cant-fail",))

    def test_a_real_floor_gates(self) -> None:
        for floors, lines, why in FLOORS:
            real = tuple(line.replace(" 0", " 80").replace("=0", "=80") for line in lines)
            files = {path: text.replace("= 0", "= 80").replace(": 0", ": 80") for path, text in floors.items()}
            with self.subTest(why=why):
                self.assertTrue(_gated(files, *real))

    def test_vitest_s_thresholds_turned_off_gate_nothing(self) -> None:
        """Vitest's `100: false` turns off the thresholds `100: true` would set (zustand)."""
        config = "export default { test: { coverage: { thresholds: { 100: false } } } }\n"
        self.assertFalse(_gated({**JS, "vitest.config.ts": config}, "npm test"))


if __name__ == "__main__":
    unittest.main()
