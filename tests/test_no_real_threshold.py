"""A threshold past any real value is no threshold (upstream #477); limits are in policy/thresholds.toml.

A function length limit no function reaches (`lizard --length 100000`) and a coverage floor of 0 (`--fail-under=0`)
are in place but not enforced, and the result names the threshold."""

from __future__ import annotations

import unittest
from collections.abc import Callable, Sequence

from project_validator import policy_tables
from project_validator.checks.coverage import coverage
from project_validator.checks.function_limits import function_limits
from project_validator.core import Status
from project_validator.facts import Command, Facts, Origin, Setting, Unknown
from project_validator.facts import coverage as coverage_facts
from project_validator.facts import limits as limit_facts
from project_validator.facts.tools import Run, Tool, ToolRun
from project_validator.tools.coverage import _gcovr, _lcov
from tests.support import checked_with_steps, command, facts_with_steps, said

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


class ThresholdThatIsNoNumberTests(unittest.TestCase):
    """A threshold that is no number (`$MIN`, a bare option) is not known: no gate, and no absence of one (#812)."""

    def test_a_coverage_threshold_that_is_no_number_is_unknown(self) -> None:
        for line in (
            "coverage report --fail-under=$MIN",
            "pytest --cov --cov-branch --cov-fail-under",
            "pytest --cov --cov-branch --cov-fail-under=${{ vars.MIN }}",
        ):
            with self.subTest(line=line):
                self.assertFalse(_gated(PYTHON, "coverage run --branch -m pytest", line))
                self.assertEqual(
                    checked_with_steps(coverage, PYTHON, "coverage run --branch -m pytest", line).status, Status.UNKNOWN
                )
        # A number beside it settles it.
        both = "coverage report --fail-under=$MIN --fail-under=90"
        self.assertEqual(
            checked_with_steps(coverage, PYTHON, "coverage run --branch -m pytest", both).status, Status.PASS
        )

    def test_a_coverage_threshold_that_is_no_number_is_unknown_with_each_tool(self) -> None:
        for files, line in (
            (RUST, "cargo llvm-cov --branch --fail-under-lines $MIN"),
            (CPP, "gcovr --branches --fail-under-branch $MIN"),
        ):
            with self.subTest(line=line):
                self.assertEqual(checked_with_steps(coverage, files, line).status, Status.UNKNOWN)
        self.assertTrue(_gated(RUST, "cargo llvm-cov --branch --fail-under-regions 80"))

    def test_a_length_limit_that_is_no_number_is_unknown(self) -> None:
        for files, lines in (
            (PYTHON, ("lizard --length $LIMIT src",)),
            ({**RUBY, ".rubocop.yml": "Metrics/MethodLength:\n  Max: <%= ENV['MAX'] %>\n"}, ("rubocop",)),
        ):
            with self.subTest(lines=lines):
                self.assertEqual(checked_with_steps(function_limits, files, *lines).status, Status.UNKNOWN)
        # A real limit beside it settles it.
        go = {**GO, ".golangci.yml": _GOLANGCI.format(lines="$LINES", statements=30)}
        self.assertEqual(checked_with_steps(function_limits, go, "golangci-lint run").status, Status.PASS)


class LimitFactsTests(unittest.TestCase):
    """How a function length run carries limits that are no number (#812)."""

    def test_a_limited_run_reads_and_guesses_nothing_unless_told(self) -> None:
        run = limit_facts.limited()
        self.assertEqual((run.read, run.heuristic, run.advisory, run.unsettled), ((), False, "", ""))
        self.assertIn(limit_facts.LIMITS, run.provides[limit_facts.FUNCTION_LENGTH])
        told = limit_facts.limited(read=("a.yml",), heuristic=True, unread="-L $X")
        self.assertEqual((told.read, told.heuristic), (("a.yml",), True))
        self.assertEqual(told.unsettled, "whether it limits function length: -L $X, not a number")
        self.assertNotIn(limit_facts.LIMITS, told.provides[limit_facts.FUNCTION_LENGTH])

    def test_only_an_active_run_with_a_limit_that_lets_everything_through_is_advisory(self) -> None:
        cases = {(True, "-L 1000"): "-L 1000", (False, "-L 1000"): "", (True, ""): "", (False, ""): ""}
        for (active, unlimited), advisory in cases.items():
            with self.subTest(active=active, unlimited=unlimited):
                self.assertEqual(limit_facts.limited(active=active, unlimited=unlimited).advisory, advisory)

    def test_limits_that_are_no_number_are_named_unless_a_number_limits(self) -> None:
        golangci = limit_facts.unlimited("golangci-lint", {"funlen.lines": 60, "funlen.statements": 40})
        both = {".golangci.yml": _GOLANGCI.format(lines="$A", statements="$B")}
        self.assertEqual(
            golangci(facts_with_steps({**GO, **both})),
            ("", "linters-settings.funlen.lines: $A, linters-settings.funlen.statements: $B"),
        )
        # With none set, nothing is judged, even if the defaults would let every function through.
        self.assertEqual(limit_facts.unlimited("Nothing", {"x": 5000})(facts_with_steps(GO)), ("", ""))

    def test_lizard_s_limits_that_are_no_number_are_named_unless_a_number_limits(self) -> None:
        cases = {
            "lizard -L $A -T nloc=$B src": ["whether it limits function length: -L $A, -T nloc=$B, not a number"],
            "lizard -L $A -L 30 src": [],
        }
        for line, reasons in cases.items():
            with self.subTest(line=line):
                found = facts_with_steps(PYTHON, line).of(Unknown)
                self.assertEqual([unknown.reason for unknown in found if unknown.tools == ("lizard",)], reasons)
        # `-L5` is a limit of 5; `-L1000` of 1000, which is none.
        self.assertEqual(checked_with_steps(function_limits, PYTHON, "lizard -L5 src").status, Status.PASS)
        self.assertEqual(checked_with_steps(function_limits, PYTHON, "lizard -L1000 src").status, Status.FAIL)


class CoverageThresholdFactsTests(unittest.TestCase):
    """What a coverage run carries for thresholds that are low or no number (#812)."""

    def test_thresholds_no_number_are_named_per_granularity_unless_a_number_gates(self) -> None:
        line, branch = coverage_facts.Granularity.LINE, coverage_facts.Granularity.BRANCH
        given = ((line, "a=$A", "$A"), (line, "b=$B", "$B"), (branch, "c=$C", "$C"), (branch, "d=0", "0"))
        self.assertEqual(coverage_facts.gated_on(given), ((), "d=0", "a=$A, b=$B, c=$C"))
        self.assertEqual(coverage_facts.floors([("a=$A", "$A"), ("b=90", "90")]), (True, "", ""))
        unread = coverage_facts.measured(line, unread="a=$A")
        self.assertEqual(unread.unsettled, "whether a threshold fails CI: a=$A, not a number")

    def test_lcov_and_gcovr_carry_their_settings_and_thresholds(self) -> None:
        line, branch = coverage_facts.Granularity.LINE, coverage_facts.Granularity.BRANCH
        rc = Setting(origin=Origin(path="ci/lcov.rc"), tool="lcov", key="branch_coverage", value="1")
        options = "--config-file ci/lcov.rc --fail-under-lines 0 --fail-under-branches $MIN"
        self.assertEqual(
            _lcov(command(f"genhtml {options} c.info"), Facts([rc])),
            coverage_facts.reported(
                line, branch, read=[rc], ungated="--fail-under-lines=0", unread="--fail-under-branches=$MIN"
            ),
        )
        self.assertEqual(
            _lcov(command(f"lcov --capture {options}"), Facts([rc])),
            coverage_facts.measured(
                line, branch, read=[rc], ungated="--fail-under-lines=0", unread="--fail-under-branches=$MIN"
            ),
        )
        cfg = Setting(origin=Origin(path="gcovr.cfg"), tool="gcovr", key="fail-under-branch", value="$MIN")
        expected = coverage_facts.reported(line, branch, read=[cfg], unread="--fail-under-branch=$MIN")
        self.assertEqual(_gcovr(command("gcovr -b"), Facts([cfg])), expected)


def _stub_run(command: Command, facts: Facts) -> Run | None:
    """A linter run of `lint`, reading its own file, matched heuristically unless an `exact` setting says not."""
    if not command.line.startswith("lint"):
        return None
    return Run(provides={}, read=("lint.yml",), heuristic=not any(s.key == "exact" for s in facts.of(Setting)))


def _keyed(key: str) -> Callable[[Facts], Sequence[Setting]]:
    return lambda facts: [setting for setting in facts.of(Setting) if setting.key == key]


def _unlimited(facts: Facts) -> tuple[str, str]:
    keys = {setting.key for setting in facts.of(Setting)}
    return ("too high" if "high" in keys else "", "max: $X" if "unread" in keys else "")


def _setting(key: str, value: object = True) -> Setting:
    return Setting(origin=Origin(path=f"{key}.yml"), tool="lint", key=key, value=value)


class LimiterTests(unittest.TestCase):
    """A function length limiter built in the test, so each mutant of `limiter` is in force (#812)."""

    def _tool(self, *, default: bool = False) -> Tool:
        rule = limit_facts.Rule(
            describe="its rule on",
            enabled=_keyed("on"),
            disabled=_keyed("off"),
            default=default,
            flagged=lambda command: "--rule" in command.line,
            unlimited=_unlimited,
        )
        return limit_facts.limiter(
            name="lint's rule",
            languages=frozenset({"Go"}),
            how="lint --rule",
            runs=_stub_run,
            rule=rule,
            reads=("lint",),
        )

    def test_a_limiter_is_a_tool_that_limits_function_length(self) -> None:
        tool = self._tool()
        self.assertEqual(
            (tool.name, tool.languages, tool.can, tool.reads),
            (
                "lint's rule",
                frozenset({"Go"}),
                {limit_facts.FUNCTION_LENGTH: {limit_facts.LIMITS: "lint --rule"}},
                ("lint",),
            ),
        )
        definition = tool.definitions[limit_facts.FUNCTION_LENGTH]
        on, off = _setting("on"), _setting("off", ("a", False))
        facts = Facts([on, off])
        self.assertEqual((definition.describe, definition.default), ("its rule on", False))
        self.assertEqual(list(definition.found(facts)), ["on.yml"])
        self.assertEqual(
            list(definition.placeholders(facts)), [("off.yml", "off.yml turns lint's rule off (off: [a, false])")]
        )
        self.assertTrue(self._tool(default=True).definitions[limit_facts.FUNCTION_LENGTH].default)

    def test_a_limiter_s_run_limits_when_its_rule_is_on(self) -> None:
        on, off, high, unread = _setting("on"), _setting("off"), _setting("high"), _setting("unread")
        cases: tuple[tuple[Tool, str, list[Setting], Run], ...] = (
            (self._tool(), "lint .", [], limit_facts.limited(active=False, read=("lint.yml",), heuristic=True)),
            (self._tool(), "lint --rule .", [], limit_facts.limited(read=("lint.yml",), heuristic=True)),
            (
                self._tool(),
                "lint .",
                [on, high],
                limit_facts.limited(read=("lint.yml", on), heuristic=True, unlimited="too high"),
            ),
            (
                self._tool(),
                "lint .",
                [on, unread],
                limit_facts.limited(read=("lint.yml", on), heuristic=True, unread="max: $X"),
            ),
            (self._tool(default=True), "lint .", [], limit_facts.limited(read=("lint.yml",), heuristic=True)),
            (
                self._tool(default=True),
                "lint .",
                [off],
                limit_facts.limited(active=False, read=("lint.yml", off), heuristic=True),
            ),
        )
        for tool, line, settings, expected in cases:
            with self.subTest(line=line, settings=[setting.key for setting in settings]):
                self.assertEqual(tool.claims(command(line), Facts(settings)), expected)
        self.assertIsNone(self._tool().claims(command("other ."), Facts()))

    def test_a_limiter_s_run_is_as_heuristic_as_the_linter_s(self) -> None:
        exact = self._tool().claims(command("lint --rule ."), Facts([_setting("exact")]))
        self.assertEqual(exact, limit_facts.limited(read=("lint.yml",)))

    def test_unlimited_weighs_set_limits_against_the_defaults_left(self) -> None:
        golangci = {"funlen.lines": 2000, "funlen.statements": None}
        lines = facts_with_steps({**GO, ".golangci.yml": "linters-settings:\n  funlen:\n    lines: 3000\n"})
        self.assertEqual(
            limit_facts.unlimited("golangci-lint", golangci)(lines),
            ("its limit lets every function through: linters-settings.funlen.lines: 3000", ""),
        )
        mixed = facts_with_steps({**GO, ".golangci.yml": _GOLANGCI.format(lines="$A", statements=30)})
        self.assertEqual(
            limit_facts.unlimited("golangci-lint", {"funlen.lines": 60, "funlen.statements": 40})(mixed), ("", "")
        )

    def test_no_limit_names_every_limit_and_counts_zero_as_one(self) -> None:
        self.assertEqual(limit_facts.no_limit([("a: 0", 0)]), "")
        self.assertEqual(
            limit_facts.no_limit([("a: 5000", 5000), ("b: 9000", 9000)]),
            "its limit lets every function through: a: 5000, b: 9000",
        )

    def test_lizard_s_limit_without_a_value_is_unknown(self) -> None:
        found = facts_with_steps(PYTHON, "lizard src -L").of(Unknown)
        reasons = [unknown.reason for unknown in found if unknown.tools == ("lizard",)]
        self.assertEqual(reasons, ["whether it limits function length: -L , not a number"])
