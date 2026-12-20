"""The Racket profile's rules, as the generic checks apply them."""

from __future__ import annotations

import unittest
from pathlib import Path

from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.coverage import coverage
from project_validator.checks.license import license_
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.core import Check, Result, Status
from project_validator.ecosystems import is_build_tree
from project_validator.ecosystems.racket import RACKET_ECOSYSTEM
from project_validator.facts.structure import Unit
from project_validator.facts.testing import RUNS, TEST
from project_validator.facts.tools import known_tools
from project_validator.questions.tooling import tool_answer
from tests.support import (
    GITHUB_WORKFLOW,
    ci,
    github_steps,
    make_context,
    run_as,
    run_check,
    temp_project,
    uses,
)

RACKET = frozenset({"Racket"})
TESTS = {"shop.rkt": "#lang racket/base\n(module+ test\n  (require rackunit)\n  (check-equal? 1 1))\n"}
RACKET_MATRIX = """\
    jobs:
      test:
        runs-on: ${{ matrix.os }}
        strategy:
          matrix:
            os: [ubuntu-latest, macos-latest]
            racket-version: ["8.12", "stable"]
            variant: [CS, BC]
        steps:
          - uses: Bogdanp/setup-racket@v1.16
            with:
              version: ${{ matrix.racket-version }}
              variant: ${{ matrix.variant }}
          - run: raco test .
    """


class TestPackageTests(unittest.TestCase):
    """A Racket X-test package (in the `tests` collection, or described as tests) is a test unit (#189)."""

    def _roles(self, info: str) -> dict[str, str]:
        files = {
            "foo-lib/info.rkt": '#lang info\n(define collection "foo")\n',
            "foo-lib/foo.rkt": "#lang racket/base\n",
            "foo-test/info.rkt": info,
            "foo-test/foo.rkt": "#lang racket/base\n(module+ test)\n",
        }
        with temp_project(files) as root:
            return {unit.directory: unit.role for unit in make_context(root).facts.of(Unit)}

    def test_a_package_of_the_tests_collection_or_described_as_tests_is_a_test_unit(self) -> None:
        for info in (
            '#lang info\n(define collection "tests")\n',
            '#lang info\n(define collection \'multi)\n(define pkg-desc "tests for \\"foo\\"")\n',
        ):
            with self.subTest(info=info):
                self.assertEqual(self._roles(info)["foo-test"], "test")

    def test_a_package_whose_tests_are_all_in_a_test_unit_is_lent_them(self) -> None:
        files = {
            "foo-lib/info.rkt": '#lang info\n(define collection "foo")\n',
            "foo-lib/foo.rkt": "#lang racket/base\n",
            "foo-test/info.rkt": '#lang info\n(define collection "tests")\n',
            "foo-test/foo.rkt": "#lang racket/base\n(module+ test)\n",
        }
        with temp_project(files) as root:
            facts = make_context(root).facts
        lent = {
            unit: tool_answer(TEST, RUNS, "Racket", facts, known_tools(), unit).lent_by
            for unit in ("foo-lib", "foo-test")
        }
        self.assertEqual(lent, {"foo-lib": ("foo-test",), "foo-test": ()})
        # Asked of no unit, the answer is the root's.
        self.assertEqual(tool_answer(TEST, RUNS, "Racket", facts, known_tools()).unit, ".")

    def test_a_library_for_testing_is_the_product(self) -> None:
        """A -test package that is a library (rackunit-style helpers) is judged by its info, not its name."""
        self.assertEqual(self._roles('#lang info\n(define collection "foo-test")\n')["foo-test"], "product")


class RecognitionTests(unittest.TestCase):
    def test_sources_and_the_package_file(self) -> None:
        files = {"info.rkt": "#lang info\n", "main.rkt": "", "scribblings/shop.scrbl": "", "data/prices.rktd": ""}
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.build_systems), (RACKET, frozenset({"raco pkg"})))
        self.assertEqual(structure.unrecognised_suffixes, ())
        with temp_project({"src/shop.rkt": ""}) as root:
            self.assertEqual(make_context(root).structure.build_systems, frozenset())

    def test_compiled_directories_are_build_trees(self) -> None:
        with temp_project({"main.rkt": "", "compiled/main_rkt.zo": "", "src/compiled/x.zo": ""}) as root:
            self.assertTrue(is_build_tree(Path(root, "compiled")))
            self.assertTrue(is_build_tree(Path(root, "src", "compiled")))
            self.assertFalse(is_build_tree(Path(root, "src")))

    def test_ci_usage(self) -> None:
        for text in ("raco test .", "raco pkg install --auto", "uses: Bogdanp/setup-racket@v1.16", "racket main.rkt"):
            with self.subTest(text=text):
                self.assertTrue(uses(RACKET_ECOSYSTEM, text))
        self.assertFalse(uses(RACKET_ECOSYSTEM, "npm test"))


class RacketTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, RACKET_ECOSYSTEM)

    def test_raco_test_runs_the_rackunit_tests(self) -> None:
        for line in ("raco test .", "raco test -x -p shop", "raco cover ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(tests_run, {**TESTS, **ci(line)}).status, Status.PASS)
        required = {"tests/shop-test.rkt": '#lang racket/base\n(require rackunit "../shop.rkt")\n(check-true #t)\n'}
        self.assertEqual(self._run(tests_run, {**required, **ci("raco test tests")}).status, Status.PASS)
        self.assertEqual(self._run(tests_run, {**TESTS, **ci("raco make main.rkt")}).status, Status.FAIL)
        self.assertEqual(self._run(tests_run, ci("raco test .")).status, Status.FAIL)

    def test_info_rkt_declares_the_license_as_an_spdx_expression(self) -> None:
        """A package's info.rkt license counts as a declaration (typed-racket, upstream #189)."""
        mit = "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        apache = (
            "                                 Apache License\n                           Version 2.0, January 2004\n"
        )
        both = {"LICENSE-MIT": mit, "LICENSE-APACHE": apache}
        cases = {
            "(define license 'MIT)": ({"LICENSE": mit}, ""),
            "(define license\n  '(Apache-2.0 OR MIT))": (both, ""),
            "(define license '(MIT AND (Apache-2.0 OR BSD-3-Clause)))": (both, "MIT AND (Apache-2.0 OR BSD-3-Clause)"),
            "(define license 'BSD-3-Clause)": ({"LICENSE": mit}, "BSD-3-Clause"),
            '(define deps \'("base"))': ({"LICENSE": mit}, ""),
        }
        for declaration, (licenses, declared) in cases.items():
            with self.subTest(declaration):
                result = run_check(license_, {"info.rkt": f"#lang info\n{declaration}\n", **licenses})
                if declared:
                    self.assertEqual(result.status, Status.WARN, result)
                    self.assertIn(f"info.rkt declares {declared}, but", result.details[0])
                else:
                    self.assertEqual(result.status, Status.PASS, result)

    def test_a_license_file_naming_the_declared_licenses_holds_them(self) -> None:
        """A LICENSE naming the declared licenses holds them; naming others does not (typed-racket, #189)."""
        pointer = (
            "This component of Racket is distributed under the under the Apache 2.0\nand MIT licenses. The user can "
            "choose the license under which they\nwill be using the software.\n\nSee the files\n  https://github.com/"
            "racket/racket/blob/master/racket/src/LICENSE-APACHE.txt\nand\n  https://github.com/racket/racket/blob/"
            "master/racket/src/LICENSE-MIT.txt\nfor the full text of the licenses.\n"
        )
        declared = {"typed-racket-lib/info.rkt": "#lang info\n(define license '(Apache-2.0 OR MIT))\n"}
        result = run_check(license_, {"LICENSE": pointer, **declared})
        self.assertEqual(result.message, "the project is licensed under Apache-2.0, MIT")
        other = {**declared, "typed-racket-lib/info.rkt": "#lang info\n(define license 'BSD-3-Clause)\n"}
        self.assertEqual(run_check(license_, {"LICENSE": pointer, **other}).status, Status.WARN)

    def test_a_license_file_the_readme_links_to_is_the_projects(self) -> None:
        """A license file in a subdirectory counts when the README links to it (frog, #189)."""
        bsd = (
            "Redistribution and use in source and binary forms, with or without modification, are permitted provided "
            "that the following conditions are met:\n\n1. Redistributions of source code must retain the above "
            "copyright notice, this list of conditions and the following disclaimer.\n\n2. Redistributions in binary "
            "form must reproduce the above copyright notice, this list of conditions and the following disclaimer in "
            "the documentation and/or other materials provided with the distribution.\n"
        )
        readme = "# Frog\n\n[![License](https://img.shields.io/badge/license-BSD-118811.svg)](frog/LICENSE)\n"
        files = {"README.md": readme, "frog/LICENSE": bsd, "frog/main.rkt": "#lang racket/base\n"}
        self.assertEqual(run_check(license_, files).message, "the project is licensed under BSD-2-Clause")
        self.assertEqual(run_check(license_, {**files, "README.md": "# Frog\n"}).message, "no license file")

    def test_raco_cover_measures_expressions_but_no_threshold_fails_ci(self) -> None:
        for line in ("raco cover .", "raco cover -f codecov -d coverage ."):
            with self.subTest(line=line):
                result = self._run(coverage, ci(line))
                self.assertEqual(
                    result,
                    Result.failed(
                        "statement coverage is reported with raco cover, but no threshold fails CI when it falls",
                        "fail CI when statement coverage falls below a threshold (a Codecov status target)",
                        cause="report-only",
                    ),
                )
        self.assertEqual(self._run(coverage, ci("raco test .")).status, Status.FAIL)

    def test_resyntax_is_a_report_only_analyser(self) -> None:
        """Resyntax only reports, never fails the build: report-only, so FAIL (upstream #278)."""
        for line in (
            'xvfb-run racket -l- resyntax/cli analyze --local-git-repository . "origin/${GITHUB_BASE_REF}"',
            "racket -l- resyntax/cli analyze --directory .",
            "raco resyntax analyze --directory .",
            "raco resyntax fix --directory .",
        ):
            with self.subTest(line=line):
                result = self._run(static_analysis, ci(line))
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(
                    "Resyntax runs in CI but cannot fail it (it only reports, as a review or a pull request of fixes)",
                    result.details,
                )
                # It already runs, so it is not suggested again.
                self.assertFalse([detail for detail in result.details if detail.startswith("consider running")])
        # Without an analyser, it fails.
        missing = self._run(static_analysis, ci("raco test ."))
        self.assertEqual(missing.status, Status.FAIL, missing)
        self.assertIn("resyntax", " ".join((missing.message, *missing.details)))

    def test_raco_fmt_rewrites_and_the_diff_enforces(self) -> None:
        enforced = ci("raco fmt -i $(git ls-files '*.rkt')", "git diff --exit-code")
        self.assertEqual(self._run(code_formatting, enforced), Result.passed("CI enforces the raco fmt style"))
        main = {"main.rkt": "#lang racket\n"}  # what it formats is there (upstream #476)
        self.assertEqual(self._run(code_formatting, {**main, **ci("raco fmt -i main.rkt")}).status, Status.FAIL)
        # Without -i, raco fmt only prints.
        self.assertEqual(self._run(code_formatting, {**main, **ci("raco fmt main.rkt")}).status, Status.FAIL)

    def test_compiled_directories_must_be_ignored(self) -> None:
        for ignored in ("compiled/\n", "**/compiled/\n", "compiled\n"):
            with self.subTest(ignored=ignored):
                self.assertEqual(self._run(vcs_ignore, {".gitignore": ignored}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.zo\n"}).status, Status.WARN)

    def test_the_default_variant_is_one_version_with_or_without_its_name(self) -> None:
        """`variant: CS` and no variant are the same version; before Racket 8.0 the default was BC (#222)."""
        named = (
            "      - uses: Bogdanp/setup-racket@v1.16\n        with:\n          version: {}\n          variant: {}\n"
        )
        unnamed = "      - uses: Bogdanp/setup-racket@v1.16\n        with:\n          version: {}\n"
        for version, variant in (("current", "CS"), ("7.9", "BC")):
            with self.subTest(version=version):
                job = "  {}:\n    runs-on: ubuntu-latest\n    steps:\n{}      - run: raco test .\n"
                workflow = (
                    f"on: push\njobs:\n{job.format('a', named.format(version, variant))}"
                    f"{job.format('b', unnamed.format(version))}"
                )
                result = self._run(platform_matrix, {".github/workflows/ci.yml": workflow})
                self.assertIn(f"1 Racket version ({version})", result.message)

    def test_the_platform_matrix_pairs_versions_with_variants(self) -> None:
        result = self._run(platform_matrix, {GITHUB_WORKFLOW: RACKET_MATRIX})
        # CS is the default variant from Racket 8.0 on: only BC is named.
        self.assertIn("4 Racket versions (8.12, 8.12 BC, stable, stable BC)", result.message)
        for files, version in (
            (ci("docker run racket/racket:8.14-full raco test ."), "8.14"),
            (ci("raco test ."), "default"),
        ):
            with self.subTest(files=files):
                self.assertIn(f"1 Racket version ({version})", self._run(platform_matrix, files).message)
        # Another action's `version` input names no Racket version.
        other = github_steps("uses: fortran-lang/setup-fortran@v1", "run: raco test .")
        other[GITHUB_WORKFLOW] = other[GITHUB_WORKFLOW].replace(
            '"uses": "fortran-lang/setup-fortran@v1"',
            '"uses": "fortran-lang/setup-fortran@v1", "with": {"version": "14"}',
        )
        self.assertIn("1 Racket version (default)", self._run(platform_matrix, other).message)
