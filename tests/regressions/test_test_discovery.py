"""Expected failures for test-discovery gaps the corpus audit found (upstream #252 to #255, #265, #279).

Tests found only at one path or name pattern; runners launched in unread ways (through node, a Leiningen alias).

Each test asserts the behaviour the upstream issue asks for; it fails until the bug is fixed, when its decorator goes.
"""

from __future__ import annotations

import json
import unittest

from project_validator.core import Check, Status
from project_validator.facts import Command
from tests.support import checks_named, ci, project_facts, run_in_layout

STATIC_ANALYSIS, TESTS_RUN, TYPE_CHECKING = checks_named("static-analysis", "tests-run", "type-checking")
JUNIT_5_IMPORT = (
    "import org.junit.jupiter.api.{annotation};\nclass ATest {{ @{annotation} void t() {{ assert true; }} }}\n"
)
JUNIT_3_CASE = (
    "import junit.framework.TestCase;\npublic class FooTest extends TestCase { public void testX() { assert true; } }\n"
)
SPOCK_SPEC = "import spock.lang.Specification\nclass FooSpec extends Specification { def 'x'() { expect: true } }\n"
MAVEN_TEST_DIRECTORY = "<project><build><testSourceDirectory>test</testSourceDirectory></build></project>\n"
KOTLIN_TEST = "import kotlin.test.Test\nclass FooTest { @Test fun x() { check(true) } }\n"
FACT = "public class AddTests { [Fact] public void Adds() { assert true; } }\n"
TEST_CSPROJ = "tests/App.Tests/App.Tests.csproj"
MTP_RUNNER = (
    "<PropertyGroup><UseMicrosoftTestingPlatformRunner>true</UseMicrosoftTestingPlatformRunner></PropertyGroup>"
)
ARCADE_PROPS = '<Project><Import Project="Sdk.props" Sdk="Microsoft.DotNet.Arcade.Sdk" /></Project>\n'
MOCHA_TEST = "describe('app', function () { it('works', function () { assert.ok(app) }) })\n"
NODE_ASSERT_TEST = "import { strict } from 'assert';\nstrict.equal(typeof validate, 'function');\n"
JEST_THROUGH_NODE = "node --experimental-vm-modules {path}jest/bin/jest.js"
UNITTEST_CASE = (
    "import unittest\n\nclass BuildTests(unittest.TestCase):\n"
    "    def test_x(self) -> None:\n        self.assertTrue(build())\n"
)
RT_SYSTEM = (
    '(defsystem "shop")\n(defsystem "shop/tests" :depends-on ("shop" "rt")\n'
    '  :perform (test-op (o s) (or (funcall (intern "DO-TESTS" (find-package "RTEST"))) (error "failed")))\n'
    '  :components ((:module "testing" :components ((:file "t")))))\n'
)
RT_RUN = """ros -e '(ql:quickload "shop/tests")' -e '(unless (rt:do-tests) (uiop:quit -1))'"""
LEIN_ALIASED = (
    '(defproject shop "0.1.0"\n  :dependencies [[org.clojure/clojure "1.12.0"]]\n'
    '  :aliases {"test-all" ["with-profile" "default:+1.11:+1.12" "test"]})\n'
)
CLOJURE_TEST = {
    "test/shop/core_test.clj": "(ns shop.core-test (:require [clojure.test :refer [deftest]]))\n(deftest t)\n"
}
EASK_COMMAND = (
    '(package "shop" "0.1.0" "Prices")\n(package-file "shop.el")\n'
    "(eask-defcommand test\n  (require 'shop-tests)\n  (ert-run-tests-batch-and-exit))\n"
)
ERT_TEST = {"test/shop-tests.el": "(require 'ert)\n(ert-deftest shop-total () (should t))\n"}


def _csproj(body: str) -> str:
    return f'<Project Sdk="Microsoft.NET.Sdk">{body}</Project>\n'


def _reference(package: str) -> str:
    return f'<ItemGroup><PackageReference Include="{package}" /></ItemGroup>'


def _scripts(**scripts: str) -> dict[str, str]:
    return {"package.json": json.dumps({"main": "index.js", "scripts": scripts})}


def _passes(test: unittest.TestCase, layout: str, selected: Check, files: dict[str, str]) -> None:
    result = run_in_layout(test, layout, selected, files)
    test.assertEqual(result.status, Status.PASS, result)


def _tests_run_in(test: unittest.TestCase, layout: str, files: dict[str, str]) -> None:
    _passes(test, layout, TESTS_RUN, files)


class JvmTestDiscoveryTests(unittest.TestCase):
    def test_junit_5_annotations_other_than_test_mark_test_methods(self) -> None:
        """@TestFactory, @ParameterizedTest, @RepeatedTest and @TestTemplate methods are tests, like @Test."""
        for annotation in ("TestFactory", "ParameterizedTest", "RepeatedTest", "TestTemplate"):
            with self.subTest(annotation=annotation):
                files = {"src/test/java/ATest.java": JUNIT_5_IMPORT.format(annotation=annotation), **ci("mvn test")}
                _tests_run_in(self, "Maven Java", files)

    def test_junit_3_test_cases_in_the_poms_test_source_directory_are_tests(self) -> None:
        """JUnit 3 `extends TestCase` classes in the POM's testSourceDirectory are tests (guava)."""
        files = {"pom.xml": MAVEN_TEST_DIRECTORY, "test/FooTest.java": JUNIT_3_CASE, **ci("./mvnw -B verify")}
        _tests_run_in(self, "Maven Java", files)

    def test_kotlin_multiplatform_test_source_sets_hold_tests(self) -> None:
        """src/jvmTest, src/commonTest and jvm/test are test source sets (okhttp, kotlinx.coroutines)."""
        for directory in ("src/jvmTest/kotlin", "src/commonTest/kotlin", "core/jvm/test", "core/common/test"):
            with self.subTest(directory=directory):
                files = {f"{directory}/FooTest.kt": KOTLIN_TEST, **ci("./gradlew test allTests")}
                _tests_run_in(self, "Gradle Kotlin", files)

    def test_spock_specifications_in_groovy_are_jvm_tests(self) -> None:
        """A Groovy `class FooSpec extends Specification` under src/test/groovy is a JVM test (liquibase)."""
        files = {"src/test/groovy/FooSpec.groovy": SPOCK_SPEC, **ci("./gradlew test")}
        _tests_run_in(self, "Gradle Kotlin", files)


class DotnetTestProjectTests(unittest.TestCase):
    def test_a_project_referencing_a_test_framework_is_a_test_project(self) -> None:
        """A .csproj referencing xunit.v3 or under the Arcade SDK is a test project (Humanizer)."""
        cases = {
            "xunit.v3": {TEST_CSPROJ: _csproj(_reference("xunit.v3"))},
            "Microsoft.Testing.Platform": {TEST_CSPROJ: _csproj(MTP_RUNNER + _reference("xunit.v3.mtp-v2"))},
            "Arcade SDK": {TEST_CSPROJ: _csproj(""), "Directory.Build.props": ARCADE_PROPS},
        }
        for name, project in cases.items():
            with self.subTest(project=name):
                files = {**project, "tests/App.Tests/AddTests.cs": FACT, **ci("dotnet test")}
                _tests_run_in(self, "MSBuild C#", files)


class JavaScriptTestLayoutTests(unittest.TestCase):
    def test_a_test_directory_run_by_a_known_runner_holds_the_tests(self) -> None:
        """`test/*.js` holds tests when a known runner runs it: mocha (express), `node --test` (got), `node test`."""
        cases = {
            "mocha test/": ({"test/app.js": MOCHA_TEST}, "mocha --reporter spec --check-leaks test/"),
            "node --test": ({"test/abort.ts": MOCHA_TEST}, "node --test --test-timeout=60000 'test/*.ts'"),
            "node test": ({"test/index.js": NODE_ASSERT_TEST}, "node test"),
        }
        for name, (tests, script) in cases.items():
            with self.subTest(runner=name):
                _tests_run_in(self, "npm JavaScript", {**tests, **_scripts(test=script), **ci("npm test")})

    def test_jest_launched_through_node_is_jest(self) -> None:
        """`node ./node_modules/jest/bin/jest.js` (Jest's ESM invocation) runs the tests (phoenix, actions/checkout)."""
        for path in ("./node_modules/", "node_modules/"):
            with self.subTest(path=path):
                script = JEST_THROUGH_NODE.format(path=path)
                _tests_run_in(self, "npm JavaScript", {"a.test.js": "", **_scripts(test=script), **ci("npm test")})

    def test_node_running_a_package_s_bin_runs_that_bin(self) -> None:
        """`node ./node_modules/.bin/jest` runs jest, as `npx jest` does (#844)."""
        for script in ("node ./node_modules/.bin/jest", "node --max-old-space-size=4096 node_modules/.bin/jest --ci"):
            with self.subTest(script=script):
                _tests_run_in(self, "npm JavaScript", {"a.test.js": "", **_scripts(test=script), **ci("npm test")})

    def test_node_launches_only_a_package_s_bin(self) -> None:
        """node's own options are skipped; a script outside `node_modules/.bin` stays node's (#844)."""
        for line, launched in (
            ("node -r ts-node/register node_modules/.bin/jest", [("node_modules/.bin/jest",)]),
            ("node tools/eslint .", []),
            ("node", []),
        ):
            with self.subTest(line=line):
                found = project_facts({"package.json": "{}", **ci(line)}).of(Command)
                self.assertEqual([each.argv for each in found if each.argv[0] != "node"], launched)

    def test_borp_runs_the_node_test_files_it_is_configured_with(self) -> None:
        """borp, a node:test runner, runs the files of .borp.yaml (fastify)."""
        files = {
            "test/a.test.js": "",
            ".borp.yaml": "files:\n  - 'test/**/*.test.js'\n",
            **_scripts(unit="borp"),
            **ci("npm run unit"),
        }
        _tests_run_in(self, "npm JavaScript", files)

    def test_an_unknown_runner_of_a_package_script_is_not_a_confident_miss(self) -> None:
        """An unknown runner of the `test` script is run or unknown, never a confident miss (zod)."""
        files = {"a.test.js": "", **_scripts(test="vitest run"), **ci("nub run test")}
        result = run_in_layout(self, "npm JavaScript", TESTS_RUN, files)
        self.assertIn(result.status, (Status.PASS, Status.UNKNOWN), result)

    def test_xo_is_an_eslint_wrapper_that_lints(self) -> None:
        """xo, an eslint wrapper, is a static analyzer (got)."""
        package = {"package.json": json.dumps({"main": "index.js", "scripts": {"test": "xo"}, "xo": {}})}
        _passes(self, "npm JavaScript", STATIC_ANALYSIS, {**package, **ci("npm test")})

    def test_a_tsconfig_extending_a_base_is_not_told_to_enable_strict(self) -> None:
        """A tsconfig extending a base cannot show strict is off, so it gets no "enable strict" hint (got)."""
        files = {"tsconfig.json": '{"extends": "@sindresorhus/tsconfig"}', "a.ts": "", **ci("npx tsc --noEmit")}
        result = run_in_layout(self, "npm JavaScript", TYPE_CHECKING, files)
        self.assertEqual(result.status, Status.PASS, result)
        self.assertFalse(any("consider enabling strict mode" in detail for detail in result.details), result)


class PythonTestFilePatternTests(unittest.TestCase):
    def test_tests_py_files_under_a_tests_directory_are_test_files(self) -> None:
        """`*tests.py` files under tests/ hold tests (mkdocs)."""
        for runner in ('python -m unittest discover -s app -p "*tests.py"', "pytest"):
            with self.subTest(runner=runner):
                files = {"src/app/tests/build_tests.py": UNITTEST_CASE, **ci(runner)}
                _tests_run_in(self, "Python pyproject", files)


class LispTestRunnerTests(unittest.TestCase):
    def test_rt_suites_under_testing_are_run_by_rt_do_tests(self) -> None:
        """`rt` suites under testing/ are run by `(rt:do-tests)` (ironclad)."""
        files = {
            "shop.asd": RT_SYSTEM,
            "testing/t.lisp": "(rtest:deftest quotationp.1 (shop:total '(1)) 1)\n",
            **ci(RT_RUN),
        }
        _tests_run_in(self, "ASDF system", files)

    def test_leiningen_aliases_and_with_profile_run_the_tests(self) -> None:
        """A project.clj alias for `lein with-profile ... test`, and that command itself, run the tests (compojure)."""
        for line in ("lein test-all", "lein with-profile default:+1.12 test"):
            with self.subTest(line=line):
                files = {"project.clj": LEIN_ALIASED, **CLOJURE_TEST, **ci(line)}
                _tests_run_in(self, "Leiningen project", files)


class EaskCommandTests(unittest.TestCase):
    def test_an_eask_command_that_runs_ert_is_a_test_run(self) -> None:
        """An Eask command calling ert-run-tests-batch-and-exit runs the tests, or is unknown, never a miss (evil)."""
        files = {"Eask": EASK_COMMAND, **ERT_TEST, **ci("eask run command test")}
        result = run_in_layout(self, "Eask package", TESTS_RUN, files)
        self.assertIn(result.status, (Status.PASS, Status.UNKNOWN), result)
