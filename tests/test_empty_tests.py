"""A test with an empty body is no test (upstream #583); one statement is enough to count."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.checks.tests_run import tests_run
from emptyproof.core import Result, Status
from emptyproof.facts.testing import only_empty
from tests.support import github_job, make_context, temp_project

CARGO = {"Cargo.toml": '[package]\nname = "p"\nversion = "0.1.0"\n'}
POM = {
    "pom.xml": "<project><modelVersion>4.0.0</modelVersion><groupId>g</groupId><artifactId>a</artifactId>"
    "<version>1</version></project>",
    "src/main/java/A.java": "class A {}\n",
}
JUNIT = "import org.junit.jupiter.api.Test;\nclass ATest {\n"
PYTHON = {"pyproject.toml": '[project]\nname = "p"\n', "p/__init__.py": "def f():\n    return 1\n"}
CMAKE = {
    "CMakeLists.txt": "cmake_minimum_required(VERSION 3.20)\nproject(p CXX)\nenable_testing()\n"
    "find_package(GTest REQUIRED)\nadd_library(lib src/lib.cpp)\nadd_executable(unit tests/unit.cpp)\n"
    "target_link_libraries(unit lib GTest::gtest_main)\ninclude(GoogleTest)\ngtest_discover_tests(unit)\n",
    "src/lib.cpp": "int f() { return 1; }\n",
}


def _run(files: Mapping[str, str], line: str) -> Result:
    with temp_project({**files, **github_job("ubuntu-latest", line)}) as root:
        return tests_run.run(make_context(root))


class EmptyBodyTests(unittest.TestCase):
    def test_a_unit_whose_tests_all_have_empty_bodies_has_none(self) -> None:
        for files, line, said in (
            (
                {**CARGO, "src/lib.rs": "pub fn f() {}\n#[cfg(test)]\nmod t {\n    #[test]\n    fn t() {}\n}\n"},
                "cargo test",
                "src/lib.rs: its tests have empty bodies",
            ),
            (
                {
                    **POM,
                    "src/test/java/ATest.java": f"{JUNIT}  @Test void t() {{}}\n}}\n",
                },
                "mvn test",
                "src/test/java/ATest.java: its tests have empty bodies",
            ),
            (
                {**CMAKE, "tests/unit.cpp": "#include <gtest/gtest.h>\nTEST(A, B) {}\n"},
                "ctest --test-dir build",
                "the tests unit runs all have empty bodies (tests/unit.cpp)",
            ),
            (
                {**PYTHON, "tests/test_p.py": "def test_t():\n    pass\n"},
                "pytest",
                "tests/test_p.py: its tests have empty bodies",
            ),
        ):
            with self.subTest(line=line):
                result = _run(files, line)
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn(said, result.message)

    def test_a_test_with_one_statement_counts(self) -> None:
        for files, line in (
            (
                {
                    **CARGO,
                    "src/lib.rs": "pub fn f() {}\n#[cfg(test)]\nmod t {\n    #[test]\n    fn t() { super::f(); }\n}\n",
                },
                "cargo test",
            ),
            (
                {
                    **POM,
                    "src/test/java/ATest.java": f"{JUNIT}  @Test void t() {{ new A(); }}\n}}\n",
                },
                "mvn test",
            ),
            (
                {**CMAKE, "tests/unit.cpp": "#include <gtest/gtest.h>\nint f();\nTEST(A, B) { EXPECT_EQ(f(), 1); }\n"},
                "ctest",
            ),
            ({**PYTHON, "tests/test_p.py": "from p import f\n\ndef test_t():\n    assert f() == 1\n"}, "pytest"),
        ):
            with self.subTest(line=line):
                self.assertEqual(_run(files, line).status, Status.PASS)

    def test_one_test_with_a_body_among_empty_ones_keeps_the_file(self) -> None:
        files = {**PYTHON, "tests/test_p.py": "def test_a():\n    pass\n\ndef test_b():\n    assert True\n"}
        self.assertEqual(_run(files, "pytest").status, Status.PASS)

    def test_a_ctest_executable_with_any_source_that_can_t_be_read_keeps_its_tests(self) -> None:
        # The build writes tests/generated.cpp, so it may hold any test.
        cmake = CMAKE["CMakeLists.txt"].replace("tests/unit.cpp)", "tests/unit.cpp tests/generated.cpp)")
        files = {**CMAKE, "CMakeLists.txt": cmake, "tests/unit.cpp": "TEST(A, B) {}\n"}
        self.assertEqual(_run(files, "ctest").status, Status.PASS)


class DeclarationTests(unittest.TestCase):
    """policy/tests.toml's `test_declarations`, framework by framework."""

    def test_each_framework_s_empty_and_full_tests(self) -> None:
        for language, empty, full in (
            (
                "Rust",
                "#[tokio::test]\nasync fn t() -> Result<(), E> {\n    // later\n}\n",
                "#[test]\nfn t() { f(); }\n",
            ),
            ("Java", "@Test\npublic void t() throws Exception {}\n", "@Test void t() { f(); }\n"),
            ("Kotlin", "@Test fun `adds two`() {}\n", "@Test fun t() = runTest { f() }\n"),
            ("Go", "func TestT(t *testing.T) {}\n", "func TestT(t *testing.T) {\n\tf()\n}\n"),
            ("C++", 'TEST_CASE("t", "[x]") { /* later */ }\n', 'TEST_CASE("t") { REQUIRE(f()); }\n'),
            ("C#", "[Fact]\npublic void T() { }\n", "[Fact]\npublic async Task T() { Assert.True(F()); }\n"),
            ("Swift", "func testT() {}\n", "@Test func t() { #expect(f()) }\n"),
            ("JavaScript", "it('t', () => {})\n", "test('t', async () => {\n  expect(f()).toBe(1)\n})\n"),
            (
                "Python",
                "class TestT:\n    def test_t(self):\n        '''Later.'''\n",
                "def test_t():\n    assert f()\n",
            ),
        ):
            with self.subTest(language=language):
                self.assertTrue(only_empty(language, empty))
                self.assertFalse(only_empty(language, full))

    def test_a_file_without_a_declaration_it_can_read_keeps_its_tests(self) -> None:
        for language, text in (
            ("Rust", "fn helper() {}\n"),
            ("Python", "def test_t(:\n"),
            ("Kotlin", 'class S : FunSpec({ test("t") {} })\n'),
        ):
            with self.subTest(language=language):
                self.assertFalse(only_empty(language, text))
