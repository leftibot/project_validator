"""The Common Lisp profile's rules, judged by the generic checks in the ASDF system and Lisp sources layouts."""

from __future__ import annotations

import unittest
from pathlib import Path

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.coverage import coverage
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from project_validator.ecosystems import is_build_tree
from project_validator.ecosystems.common_lisp import LISP_ECOSYSTEM
from tests.support import GITHUB_WORKFLOW, ci, github_action, make_context, run_as, temp_project, uses

LISP = frozenset({"Common Lisp"})
TESTS = {"tests/main.lisp": "(def-suite shop-suite)\n(test total (is (= 6 (shop:total '(1 2 3)))))\n"}
TEST_SYSTEM = 'sbcl --non-interactive --eval "(asdf:test-system :shop)"'
LISP_MATRIX = """\
    jobs:
      test:
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-latest, macos-latest]
            lisp: [sbcl-bin, ccl-bin]
        env:
          LISP: ${{ matrix.lisp }}
        steps:
          - uses: 40ants/setup-lisp@v4
          - run: ros run --eval '(asdf:test-system :shop)'
    """


class RecognitionTests(unittest.TestCase):
    def test_sources_and_system_definitions(self) -> None:
        with temp_project({"src/shop.lisp": "", "src/kernel.cl": "", "roswell/shop.ros": "", "shop.asd": ""}) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.build_systems), (LISP, frozenset({"ASDF"})))
        self.assertEqual(structure.unrecognised_suffixes, ())
        # A .cl file alone may be OpenCL.
        with temp_project({"kernels/add.cl": "__kernel void add() {}\n"}) as root:
            self.assertEqual(make_context(root).structure.languages, frozenset())

    def test_qlots_directory_is_a_build_tree(self) -> None:
        with temp_project({"shop.asd": "", ".qlot/setup.lisp": ""}) as root:
            self.assertTrue(is_build_tree(Path(root, ".qlot")))
            self.assertFalse(is_build_tree(Path(root, "src")))

    def test_ci_usage(self) -> None:
        for text in (TEST_SYSTEM, "ros install sbcl-bin", "qlot exec rove shop.asd", "uses: 40ants/setup-lisp@v4"):
            with self.subTest(text=text):
                self.assertTrue(uses(LISP_ECOSYSTEM, text))
        self.assertFalse(uses(LISP_ECOSYSTEM, "npm test"))


class CommonLispTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, LISP_ECOSYSTEM)

    def test_the_test_op_runs_the_tests(self) -> None:
        for line in (TEST_SYSTEM, "ros run --eval '(rove:run :shop/tests)'", "qlot exec rove shop.asd"):
            with self.subTest(line=line):
                files = {**TESTS, "shop.asd": '(defsystem "shop")\n', **ci(line)}
                self.assertEqual(self._run(tests_run, files).status, Status.PASS)
        action = {**TESTS, **github_action("40ants/run-tests@v2", **{"asdf-system": "shop"})}
        self.assertEqual(self._run(tests_run, action).status, Status.PASS)
        parachute = {"t/shop.lisp": "(define-test total (is = 6 (shop:total '(1 2 3))))\n", **ci(TEST_SYSTEM)}
        self.assertEqual(self._run(tests_run, parachute).status, Status.PASS)
        self.assertEqual(
            self._run(tests_run, {**TESTS, **ci("sbcl --eval '(asdf:load-system :shop)'")}).status, Status.FAIL
        )
        self.assertEqual(self._run(tests_run, ci(TEST_SYSTEM)).status, Status.FAIL)

    def test_sb_cover_counts_branches(self) -> None:
        ungated = Result.failed(
            "branch coverage is reported with sb-cover, but no threshold fails CI when it falls",
            "fail CI when branch coverage falls below a threshold (a Codecov status target)",
            cause="report-only",
        )
        on_the_line = ci("sbcl --eval '(require :sb-cover)' --eval '(asdf:test-system :shop)'")
        self.assertEqual(self._run(coverage, on_the_line), ungated)
        scripted = {"ci/coverage.lisp": "(require :sb-cover)\n(asdf:test-system :shop)\n", **ci(TEST_SYSTEM)}
        self.assertEqual(self._run(coverage, scripted), ungated)
        token = github_action("40ants/run-tests@v2", **{"asdf-system": "shop", "coveralls-token": "${{ secrets.T }}"})
        self.assertEqual(self._run(coverage, token), ungated)
        self.assertEqual(
            self._run(coverage, github_action("40ants/run-tests@v2", **{"asdf-system": "shop"})).status, Status.FAIL
        )
        self.assertEqual(self._run(coverage, ci(TEST_SYSTEM)).status, Status.FAIL)

    def test_sblint_is_the_warning_set_and_the_analyzer(self) -> None:
        self.assertEqual(
            self._run(compiler_warnings, ci("qlot exec sblint shop.asd")),
            Result.passed("strict Lisp compiler lints are enabled: sblint"),
        )
        system = {"shop.asd": '(defsystem "shop")\n'}  # the system it lints is there (upstream #476)
        self.assertEqual(self._run(static_analysis, {**system, **ci("sblint shop.asd")}), Result.passed("sblint runs"))
        self.assertEqual(self._run(compiler_warnings, ci("ros install cxxxr/sblint")).status, Status.FAIL)
        self.assertEqual(self._run(static_analysis, ci(TEST_SYSTEM)).status, Status.FAIL)

    def test_compiler_warnings_fail_the_build_with_uiop(self) -> None:
        passed = Result.passed("warnings are treated as errors with uiop:*compile-file-warnings-behaviour* :error")
        on_the_line = ci(
            "sbcl --eval '(setf uiop:*compile-file-warnings-behaviour* :error)' --eval '(asdf:test-system :shop)'"
        )
        self.assertEqual(self._run(warnings_as_errors, on_the_line), passed)
        in_a_script = {"ci/build.lisp": "(setf uiop:*compile-file-failure-behaviour* :error)\n"}
        self.assertEqual(self._run(warnings_as_errors, in_a_script), passed)
        self.assertEqual(self._run(warnings_as_errors, ci(TEST_SYSTEM)).status, Status.FAIL)

    def test_compiled_files_and_qlots_directory_must_be_ignored(self) -> None:
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.fasl\n.qlot/\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.lx64fsl\n/.qlot\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.fasl\n"}).status, Status.WARN)

    def test_the_platform_matrix_counts_implementations(self) -> None:
        result = self._run(platform_matrix, {GITHUB_WORKFLOW: LISP_MATRIX})
        self.assertIn("2 Lisp implementations (ccl-bin, sbcl-bin)", result.message)
        for line, implementation in (
            ("ros install ecl && ros run --eval '(asdf:test-system :shop)'", "ecl"),
            (f"ros use ccl-bin/1.12.2 && {TEST_SYSTEM}", "ccl-bin/1.12.2"),
            ("docker run clfoundation/sbcl:2.3.0 sbcl --eval '(asdf:test-system :shop)'", "sbcl:2.3.0"),
            (TEST_SYSTEM, "default"),
        ):
            with self.subTest(line=line):
                self.assertIn(f"1 Lisp implementation ({implementation})", self._run(platform_matrix, ci(line)).message)
