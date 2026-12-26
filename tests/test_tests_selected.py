"""Test runs that select no test (upstream #477): a skip flag (`mvn test -DskipTests`) or a filter no test name
matches (`phpunit --filter NoSuchTest`). Such a run is inert, naming the setting: no test run and no coverage. A
filter the validator can't read, or one a test name may match, leaves the run as it is and is not unknown."""

from __future__ import annotations

import unittest

from project_validator.checks.coverage import coverage
from project_validator.checks.tests_run import tests_run
from project_validator.core import Result, Status
from project_validator.facts import Unknown
from project_validator.facts.coverage import COVERAGE
from project_validator.facts.testing import TEST
from project_validator.facts.tools import InertRun, Run, Tool, ToolRun, tool_runs
from tests.support import checked_with_steps, ci, facts_with_steps, make_context, temp_project

_POM = "<project><modelVersion>4.0.0</modelVersion><artifactId>shop</artifactId></project>\n"
_NO_MATCH = "no test's name matches -k no_such_test"
JAVA = {
    "pom.xml": _POM,
    "src/main/java/shop/Shop.java": "package shop; class Shop {}\n",
    "src/test/java/shop/ShopTest.java": "package shop;\nimport org.junit.jupiter.api.Test;\n"
    "class ShopTest { @Test void buys() { assert true; } }\n",
}
GRADLE = {"build.gradle": "plugins { id 'java' }\n", **{path: text for path, text in JAVA.items() if path != "pom.xml"}}
GO = {
    "go.mod": "module shop\n",
    "main.go": "package main\n",
    "main_test.go": 'package main\nimport "testing"\nfunc TestShop(t *testing.T) { t.Helper() }\n',
}
PHP = {
    "composer.json": '{"name": "shop/shop", "require-dev": {"phpunit/phpunit": "^10"}}',
    "phpunit.xml": "<phpunit/>",
    "src/Shop.php": "<?php\nclass Shop {}\n",
    "tests/ShopTest.php": "<?php\nclass ShopTest extends TestCase { public function testBuys() {} }\n",
}
RUST = {
    "Cargo.toml": "[package]\nname = 'shop'\nversion = '0.1.0'\n",
    "src/lib.rs": "#[cfg(test)]\nmod tests {\n    #[test]\n    fn buys() { assert!(true); }\n}\n",
}
DOTNET = {
    "Shop.csproj": '<Project Sdk="Microsoft.NET.Sdk"></Project>',
    "Shop.cs": "class Shop {}\n",
    "tests/Shop.Tests.csproj": '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>'
    '<PackageReference Include="xunit" /></ItemGroup></Project>',
    "tests/ShopTests.cs": "public class ShopTests { [Fact] public void Buys() { assert true; } }\n",
}
PYTHON = {
    "pyproject.toml": "[project]\nname = 'shop'\n",
    "src/shop.py": "x = 1\n",
    "tests/test_shop.py": "def test_buys():\n    assert True\n",
}


def _runs(files: dict[str, str], line: str) -> tuple[set[str], set[tuple[str, str]]]:
    facts = facts_with_steps(files, line)
    return {run.tool for run in facts.of(ToolRun)}, {(run.tool, run.reason) for run in facts.of(InertRun)}


def _tests_run(files: dict[str, str], line: str) -> Result:
    return checked_with_steps(tests_run, files, line)


# (the project, the step that selects no test, the test runner, why)
CASES = (
    (JAVA, "./mvnw test -DskipTests", "mvn test or gradle test", "it skips the tests (-DskipTests)"),
    (
        JAVA,
        "mvn -B verify -Dmaven.test.skip=true",
        "mvn test or gradle test",
        "it skips the tests (-Dmaven.test.skip=true)",
    ),
    (GRADLE, "./gradlew build -x test", "mvn test or gradle test", "it skips the tests (-x=test)"),
    (GO, "go test -run '^$' ./...", "go test", "it selects no test (-run=^$)"),
    (
        PHP,
        "vendor/bin/phpunit --filter NoSuchTest",
        "phpunit, pest or composer test",
        "no test's name matches --filter NoSuchTest",
    ),
    (RUST, "cargo test no_such_test", "cargo test", "no test's name matches no_such_test"),
    (DOTNET, "dotnet test --filter NoSuchTest", "dotnet test", "no test's name matches --filter NoSuchTest"),
    (PYTHON, "pytest -k no_such_test", "pytest", "no test's name matches -k no_such_test"),
)


class TestsThatSelectNothingTests(unittest.TestCase):
    def test_a_run_that_selects_no_test_is_no_test_run(self) -> None:
        for files, line, runner, why in CASES:
            with self.subTest(line=line):
                runs, inert = _runs(files, line)
                self.assertNotIn(runner, runs)
                self.assertIn((runner, why), inert)

    def test_the_finding_names_the_setting(self) -> None:
        for files, line, runner, why in CASES:
            with self.subTest(line=line):
                result = _tests_run(files, line)
                self.assertNotEqual(result.status, Status.PASS, result)
                self.assertIn(f"{runner} runs in CI but checks nothing ({why})", result.details, result)

    def test_the_same_run_without_the_setting_runs_the_tests(self) -> None:
        for files, line in (
            (JAVA, "./mvnw test"),
            (GRADLE, "./gradlew build"),
            (GO, "go test ./..."),
            (PHP, "vendor/bin/phpunit"),
            (RUST, "cargo test"),
            (DOTNET, "dotnet test"),
            (PYTHON, "pytest"),
        ):
            with self.subTest(line=line):
                self.assertEqual(_tests_run(files, line).status, Status.PASS)

    def test_a_filter_a_test_s_name_matches_runs_that_test(self) -> None:
        for files, line in (
            (PHP, "vendor/bin/phpunit --filter testBuys"),
            (PHP, "vendor/bin/phpunit --filter shoptest"),
            (RUST, "cargo test buys"),
            (RUST, "cargo test -p shop tests"),
            (DOTNET, "dotnet test --filter Buys"),
            (DOTNET, "dotnet test --filter FullyQualifiedName~ShopTests"),
            (PYTHON, "pytest -k buys"),
            (GO, "go test -run TestShop ./..."),
        ):
            with self.subTest(line=line):
                self.assertEqual(_tests_run(files, line).status, Status.PASS)

    def test_a_filter_the_validator_can_t_read_is_unknown(self) -> None:
        """It may select no test: docs/rules.md section 8, the unknown rule (#889)."""
        cases = (
            (PYTHON, "pytest -k 'not slow'", "-k not slow"),
            (PHP, "vendor/bin/phpunit --filter '/::testBuy.*/'", "--filter /::testBuy.*/"),
            (DOTNET, "dotnet test --filter 'Category!=Slow'", "--filter Category!=Slow"),
            (RUST, "cargo test shop::tests::buys", "shop::tests::buys"),
            (GO, "go test -run 'Test.*/sub' ./...", "-run Test.*/sub"),
        )
        found = [_tests_run(files, line) for files, line, _given in cases]
        self.assertEqual([result.status for result in found], [Status.UNKNOWN] * len(cases))
        reasons = [f"which tests {given} selects is not read" for _files, _line, given in cases]
        self.assertEqual(
            [reason in " ".join(result.details) for result, reason in zip(found, reasons, strict=True)],
            [True] * len(cases),
        )

    def test_beside_a_run_of_every_test_an_unread_filter_decides_nothing(self) -> None:
        self.assertEqual(checked_with_steps(tests_run, PYTHON, "pytest -k 'not slow'", "pytest").status, Status.PASS)

    def test_the_coverage_such_a_run_measures_goes_too(self) -> None:
        """`phpunit --filter NoSuchTest --path-coverage` earns no path coverage."""
        line = "vendor/bin/phpunit --filter NoSuchTest --path-coverage --coverage-clover clover.xml"
        runs, inert = _runs(PHP, line)
        self.assertEqual(runs, set())
        self.assertIn(("PHPUnit", "no test's name matches --filter NoSuchTest"), inert)
        self.assertNotEqual(checked_with_steps(coverage, PHP, line).status, Status.PASS)

    def test_a_run_of_tests_and_their_coverage_in_one_is_inert_too(self) -> None:
        """No tool here gives both in one run; one made for the test does."""
        both = Run(provides={TEST: frozenset({"runs"}), COVERAGE: frozenset({"line"})})
        tool = Tool(name="both", languages=frozenset({"Python"}), can={}, claims=lambda command, facts: both)
        facts = facts_with_steps(PYTHON, "pytest -k no_such_test")
        found = [run for run in tool_runs(facts, [tool]) if run.origin.path.startswith(".github")]
        self.assertEqual([(type(run), getattr(run, "reason", "")) for run in found], [(InertRun, _NO_MATCH)])

    def test_a_filter_through_a_launcher_selects_for_the_coverage_run_too(self) -> None:
        runs, inert = _runs(PYTHON, "coverage run --branch -m pytest -k no_such_test")
        self.assertEqual(runs, set())
        self.assertIn(("coverage.py", "no test's name matches -k no_such_test"), inert)


if __name__ == "__main__":
    unittest.main()


_TEST = "def test_x():\n    assert 1 + 1 == 2\n"
TWO_FOLDERS = {
    "pyproject.toml": "[project]\nname = 'p'\n",
    "p/__init__.py": "X = 1\n",
    "tests/a/test_a.py": _TEST,
    "tests/b/test_b.py": _TEST,
}


class PathSelectionTests(unittest.TestCase):
    """Every test file is selected by a run: a run naming paths leaves the rest out (docs/rules.md section 8, #889)."""

    def test_a_test_file_no_run_selects_fails_naming_it(self) -> None:
        result = checked_with_steps(tests_run, TWO_FOLDERS, "pytest tests/a")
        self.assertEqual(
            result,
            Result.failed(
                "test_*.py, *_test.py or tests/*_tests.py files: 2 files, run by pytest, but no run selects 1 test "
                "file",
                "tests/b/test_b.py",
                "run every test file in CI: add the paths left out, or run the whole suite",
            ),
        )

    def test_runs_that_together_select_every_file_pass(self) -> None:
        steps = (("pytest tests/a", "pytest tests/b"), ("pytest tests",), ("pytest tests/a", "pytest"))
        found = [checked_with_steps(tests_run, TWO_FOLDERS, *each).status for each in steps]
        self.assertEqual(found, [Status.PASS] * 3)

    def test_runs_in_auxiliary_code_select_its_test_files(self) -> None:
        """Python tooling in a C++ project, named auxiliary: its own runs decide which of its test files run."""
        files = {
            "CMakeLists.txt": "project(app CXX)\nenable_testing()\nadd_test(NAME t COMMAND app)\n",
            "src/main.cpp": "int main() { return 0; }\n",
            "scripts/release.py": "import sys\n",
            "scripts/tests/a/test_a.py": _TEST,
            "scripts/tests/b/test_b.py": _TEST,
            **ci("ctest", "cd scripts && pytest tests/a"),
        }
        with temp_project(files) as root:
            result = tests_run.run(make_context(root, auxiliary=("tooling",)))
        found = {place.ecosystem: (place.result.status, place.result.details[:1]) for place in result.places}
        self.assertEqual(found["Python"], (Status.FAIL, ("scripts/tests/b/test_b.py",)))

    def test_an_unread_filter_is_an_unread_command_of_its_tool(self) -> None:
        facts = facts_with_steps(PYTHON, "pytest -k 'not slow'")
        found = [
            (fact.subject, fact.tools, fact.languages, fact.job, fact.hides)
            for fact in facts.of(Unknown)
            if "selects is not read" in fact.reason
        ]
        self.assertEqual(
            found,
            [("the pytest run", ("pytest",), frozenset({"Python"}), ".github/workflows/ci.yml:build", "commands")],
        )
