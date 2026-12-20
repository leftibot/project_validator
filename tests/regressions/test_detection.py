"""Expected failures for detection bugs the corpus audit found (upstream #182 to #189, #228, #230, #283).

Each test asserts which languages, roles, units and CI jobs are seen; when fixed it passes and its decorator goes."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.committed_artifacts import committed_artifacts
from project_validator.checks.data_wellformed import data_wellformed
from project_validator.checks.schema_declared import schema_declared
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.core import Status
from project_validator.facts.auxiliary import STRAY, AuxiliaryCode, Selectors
from project_validator.facts.jobs import Job
from project_validator.facts.roles import fixture_data, role
from project_validator.project_map import ProjectStructure
from project_validator.questions.testing import tests
from tests.layouts.openapi import OPENAPI
from tests.layouts.xml_schemas import XSD
from tests.support import GITHUB_WORKFLOW, ci_jobs, github_job, github_steps, make_context, run_check, temp_project

RUST = {
    "Cargo.toml": '[package]\nname = "shop"\nversion = "0.1.0"\n',
    "src/lib.rs": "#[test]\nfn t() { assert!(true); }\n",
}
PYTHON = {"pyproject.toml": "[project]\nname = 'x'\n", "src/x.py": "", "Makefile": "lint:\n\truff check .\n"}
JAVA = {"pom.xml": "<project/>\n", "src/main/java/Main.java": "class Main {}\n"}
MAVEN_TEST_RESOURCE = "src/test/resources/broken.json"
# A `flutter create` output: the pubspec's `flutter:` section and the generated platform runners beside it.
FLUTTER = {
    "pubspec.yaml": "name: shop\nenvironment:\n  sdk: ^3.5.0\ndependencies:\n  flutter:\n    sdk: flutter\nflutter:\n"
    "  uses-material-design: true\n",
    "lib/main.dart": "void main() { assert true; }\n",
    "linux/CMakeLists.txt": "cmake_minimum_required(VERSION 3.13)\nproject(runner LANGUAGES CXX)\n",
    "linux/flutter/generated_plugin_registrant.cc": '#include "generated_plugin_registrant.h"\n',
    "ios/Runner.xcodeproj/project.pbxproj": "// !$*UTF8*$!\n",
    "ios/RunnerTests/RunnerTests.swift": (
        "import XCTest\nclass RunnerTests: XCTestCase { func testExample() { XCTAssertTrue(true) } }\n"
    ),
    "android/app/src/main/kotlin/com/example/shop/MainActivity.kt": "package com.example.shop\nclass MainActivity\n",
}
# http4s's flake: a developer shell for sbt, with no `packages` or `checks` output.
DEV_SHELL_FLAKE = (
    "{\n  outputs = { self, nixpkgs }: let pkgs = nixpkgs.legacyPackages.x86_64-linux; in {\n"
    "    devShell.x86_64-linux = pkgs.mkShell { packages = [ pkgs.cargo ]; };\n"
    "    devShells.x86_64-linux.default = pkgs.mkShell { packages = [ pkgs.cargo ]; };\n  };\n}\n"
)
SHELL_NIX = "{ pkgs ? import <nixpkgs> {} }: pkgs.mkShell { }\n"
# Racket's multi-package convention: a meta-package, a -lib and a -test package.
RACKET_PACKAGES = {
    "foo/info.rkt": '#lang info\n(define collection \'multi)\n(define deps \'("foo-lib" "foo-test"))\n',
    "foo-lib/info.rkt": '#lang info\n(define collection "foo")\n(define deps \'("base"))\n',
    "foo-lib/foo.rkt": "#lang racket/base\n(provide total)\n(define (total xs) (apply + xs))\n",
    "foo-test/info.rkt": '#lang info\n(define collection "tests")\n(define pkg-desc "tests for \\"foo\\"")\n',
    "foo-test/foo-test.rkt": "#lang racket/base\n(module+ test\n  (require rackunit foo)\n"
    "  (check-equal? (total '(1)) 1))\n",
}
BARE_XSD = XSD.replace(' xmlns="urn:example:catalog"\n           targetNamespace="urn:example:catalog"', "")
DART_TEST = "import 'package:test/test.dart';\nvoid main() {\n  test('adds', () {});\n}\n"
# h3's 32-bit sanitizer job: clang by `CC`, and gcc only named by the multilib package it installs.
CLANG_MULTILIB = {
    "runs-on": "ubuntu-latest",
    "env": {"CC": "clang"},
    "steps": [
        {"run": "sudo apt-get install gcc-multilib libc6-dev-i386"},
        {"run": "cmake -DCMAKE_C_FLAGS=-fsanitize=address -B build"},
        {"run": "cmake --build build"},
    ],
}


def _structure(files: Mapping[str, str]) -> ProjectStructure:
    """The map of a throw-away project of `files`."""
    with temp_project(files) as root:
        return make_context(root).structure


def _root_unit_languages(files: Mapping[str, str]) -> frozenset[str]:
    [root] = (unit for unit in _structure(files).units if unit.directory == ".")
    return root.languages


def _root_unit_tests(files: Mapping[str, str], language: str) -> tuple[str, ...]:
    """The test files of `language` the root unit of a throw-away project of `files` is said to have."""
    with temp_project(files) as root:
        [answer] = (unit for unit in tests(language, make_context(root).facts).units if unit.unit == ".")
    return answer.definitions()


def _job(files: Mapping[str, str]) -> Job:
    [job] = ci_jobs(files)
    return job


class AuxiliaryLanguageTests(unittest.TestCase):
    def test_test_data_adds_no_language_and_a_docs_script_is_the_products(self) -> None:
        """C test fixtures beside a Rust crate are test data; a docs script is product, asked for tests (ripgrep)."""
        files = {**RUST, "tests/fixtures/sleeper.c": "int main() {}\n", "docs/theme.js": "x\n"}
        self.assertEqual(_root_unit_languages(files), frozenset({"Rust", "JavaScript"}))
        result = run_check(tests_run, {**files, **github_job("ubuntu-latest", "cargo test")})
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("JavaScript: no tests found", result.message)

    def test_a_language_of_a_few_stray_files_is_the_products(self) -> None:
        """Every language is asked every check, however few its files (was auxiliary, #182)."""
        crate = {**RUST, "src/lib.rs": "fn f() { assert!(true); }\n" * 200}
        stray = {**crate, "install.sh": "#!/bin/sh\ncargo install --path .\n", "completions/bash/x": ""}
        self.assertEqual(_root_unit_languages(stray), frozenset({"Rust", "Shell"}))
        result = run_check(tests_run, {**stray, **github_job("ubuntu-latest", "cargo test")})
        self.assertIn("Shell: no tests found", result.message)

    def test_a_language_of_more_files_or_lines_or_in_a_source_folder_is_the_products(self) -> None:
        crate = {**RUST, "src/lib.rs": "fn f() { assert!(true); }\n" * 200}
        cases = {
            "four files": {f"script{index}.sh": "true\n" for index in range(4)},
            "2% of the lines": {"install.sh": "true\n" * 5},
            "in a source folder": {"src/build.sh": "true\n"},
        }
        for name, scripts in cases.items():
            with self.subTest(case=name):
                self.assertEqual(_root_unit_languages({**crate, **scripts}), frozenset({"Rust", "Shell"}))

    def test_a_stray_language_s_tests_are_test_code(self) -> None:
        """One root script plus three test scripts: Shell is the product's; stray selection marks the tests apart."""
        crate = {**RUST, "src/lib.rs": "fn f() { assert!(true); }\n" * 200, "install.sh": "true\n"}
        tests = {f"tests/run{index}.sh": "true\n" * 20 for index in range(3)}
        self.assertEqual(_root_unit_languages({**crate, **tests}), frozenset({"Rust", "Shell"}))
        stray = Selectors.parse((), (), (), {"Shell"})
        self.assertEqual(stray.matching("install.sh", "Shell"), STRAY)
        self.assertEqual(stray.matching("tests/run0.sh", "Shell"), "only in test code")

    def test_a_language_a_build_declares_or_of_the_products_ecosystem_or_alone_is_not_stray(self) -> None:
        crate = {**RUST, "src/lib.rs": "fn f() { assert!(true); }\n" * 200}
        cpp = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "int f();\n" * 200}
        cases = {
            "declared by a build file": ({**crate, "pyproject.toml": "[project]\nname = 'x'\n", "x.py": ""}, "Python"),
            "of the product's ecosystem": ({**cpp, "helper.c": "int g;\n"}, "C"),
            "the only language": ({"install.sh": "true\n", "config.yaml": "a: 1\n" * 100}, "Shell"),
        }
        for name, (files, language) in cases.items():
            with self.subTest(case=name):
                self.assertIn(language, _root_unit_languages(files))

    def test_primary_keeps_a_stray_language_the_products(self) -> None:
        crate = {**RUST, "src/lib.rs": "fn f() { assert!(true); }\n" * 200, "install.sh": "true\n"}
        with temp_project(crate) as root:
            context = make_context(root, primary=("rust", "shell"))
            self.assertEqual(context.facts.of(AuxiliaryCode)[0].stray, ())

    def test_a_format_only_in_auxiliary_files_is_not_the_products(self) -> None:
        """Notebooks among the tests are auxiliary: labelled, and failing at half weight until run or named test data
        (black; #934)."""
        notebook = '{"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": []}\n'
        files = {**RUST, "tests/data/jupyter/a.ipynb": notebook, **github_job("ubuntu-latest", "cargo test")}
        result = run_check(tests_run, files)
        self.assertEqual(result.status, Status.FAIL, result)
        self.assertIn("Jupyter (tests only)", result.message)

    def test_editor_settings_files_are_not_sources(self) -> None:
        """Emacs's `.dir-locals.el` adds no language (clj-kondo)."""
        settings = {".dir-locals.el": '((nil . ((cider-clojure-cli-aliases . ":test"))))\n'}
        structure = _structure({"deps.edn": "{}\n", "src/a.clj": "(ns a)\n", **settings})
        self.assertEqual(structure.languages, frozenset({"Clojure"}))

    def test_a_style_file_markdownlint_reads_is_not_a_source(self) -> None:
        """The markdownlint rules file `.mdlrc` names is settings in Ruby syntax, not Ruby code (kubespray)."""
        style = {
            ".mdlrc": 'style "#{File.dirname(__FILE__)}/.md_style.rb"\n',
            ".md_style.rb": "all\nexclude_rule 'MD013'\n",
            "docs/style/rules.rb": "rule 'MD007', :indent => 2\n",
        }
        structure = _structure({"deps.edn": "{}\n", "src/a.clj": "(ns a)\n", **style})
        self.assertEqual(structure.languages, frozenset({"Clojure", "Ruby"}))
        del style["docs/style/rules.rb"]
        structure = _structure({"deps.edn": "{}\n", "src/a.clj": "(ns a)\n", **style})
        self.assertEqual(structure.languages, frozenset({"Clojure"}))


class RoleBelowSourceRootTests(unittest.TestCase):
    def test_a_test_directory_below_a_source_root_names_the_test_role(self) -> None:
        """src/test, pkg/**/testdata and src/**/__tests__/fixtures hold tests and their data."""
        for path in (MAVEN_TEST_RESOURCE, "pkg/x/testdata/bad.json", "src/__tests__/fixtures/x/package.json"):
            with self.subTest(path=path):
                self.assertEqual(role(path), "test")

    def test_a_corpus_is_a_test_suite_s_data(self) -> None:
        """A corpus/ directory is test data (upstream #235, clj-kondo, Dist-Zilla)."""
        for path in ("corpus/acme/core.clj", "corpus/dist/DZT/lib/DZT.pm"):
            with self.subTest(path=path):
                self.assertEqual(role(path), "test")
                self.assertTrue(fixture_data(path))
        result = run_check(committed_artifacts, {"deps.edn": "{}\n", "src/a.clj": "(ns a)\n", "corpus/x/A.class": ""})
        self.assertEqual(result.status, Status.PASS, result)

    def test_a_jest_test_directory_is_the_test_role(self) -> None:
        """`__test__/` (singular, used by actions/checkout) holds tests, below a source root too."""
        for path in ("__test__/git-auth-helper.test.ts", "src/__test__/main.test.ts"):
            with self.subTest(path=path):
                self.assertEqual(role(path), "test")

    def test_an_externals_directory_is_vendored(self) -> None:
        """scikit-learn's `sklearn/externals/` carries other projects' packages."""
        self.assertEqual(role("sklearn/externals/_packaging/version.py"), "vendored")

    def test_malformed_test_data_below_a_source_root_is_reported_not_judged(self) -> None:
        """A deliberately broken fixture under src/test/resources is test data and does not fail the project."""
        result = run_check(
            data_wellformed, {**JAVA, MAVEN_TEST_RESOURCE: "{\n", **github_job("ubuntu-latest", "mvn verify")}
        )
        self.assertEqual(result.status, Status.PASS, result)


class FlutterScaffoldingTests(unittest.TestCase):
    def test_flutter_platform_directories_are_the_flutter_builds_own(self) -> None:
        """Flutter's platform runners (android/, ios/, linux/) add no language and no CMake or Xcode build (bloc)."""
        structure = _structure(FLUTTER)
        self.assertEqual(structure.languages, frozenset({"Dart"}))
        self.assertEqual(structure.build_systems, frozenset({"pub"}))


class NixDevShellTests(unittest.TestCase):
    def test_a_dev_shell_is_not_a_nix_build_of_the_product(self) -> None:
        """A devShells-only flake or a lone shell.nix is a developer environment, not judged as a Nix build (http4s)."""
        cases = (
            {"flake.nix": DEV_SHELL_FLAKE, **github_job("ubuntu-latest", "nix develop -c cargo test")},
            {"shell.nix": SHELL_NIX, **github_job("ubuntu-latest", "cargo test")},
        )
        for files in cases:
            with self.subTest(files=sorted(files)):
                result = run_check(tests_run, {**RUST, **files})
                self.assertNotEqual(result.status, Status.FAIL, result)


class RacketMultiPackageTests(unittest.TestCase):
    def test_the_test_package_tests_its_siblings(self) -> None:
        """In Racket's X, X-lib, X-test layout, the -test package's suite tests X and X-lib (typed-racket)."""
        ci = github_job("ubuntu-latest", "raco pkg install --auto foo-lib/ foo-test/", "raco test foo-test/")
        result = run_check(tests_run, {**RACKET_PACKAGES, **ci})
        self.assertEqual(result.status, Status.PASS, result)


class ContentFormatOwnershipTests(unittest.TestCase):
    def test_a_content_detected_format_belongs_to_the_unit_holding_the_files(self) -> None:
        """A content-detected format is judged in the unit holding it, not the root (docbook, hledger-web)."""
        docbook = {"sub/build.gradle": "plugins { id 'java' }\n", "sub/src/main/java/A.java": "", "sub/a.xsd": BARE_XSD}
        with self.subTest(project="docbook"):
            result = run_check(schema_declared, docbook)
            self.assertEqual(result.status, Status.FAIL, result)
            self.assertIn("sub/a.xsd: no targetNamespace", result.details)
        hledger = {
            "cabal.project": "packages: web\n",
            "web/web.cabal": "cabal-version: 3.0\nname: web\nversion: 0.1\nlibrary\n  exposed-modules: W\n",
            "web/src/W.hs": "module W where\n",
            "web/config/openapi.yaml": OPENAPI,
        }
        with self.subTest(project="hledger"):
            result = run_check(schema_declared, hledger)
            self.assertEqual(result.message, "1 OpenAPI file declares its version (openapi) and info.version")


class TestUnitRunTests(unittest.TestCase):
    def test_a_test_units_test_run_runs_the_tests_of_every_unit(self) -> None:
        """A test unit naming no unit it tests counts for every unit (#230, serde); its clippy run lints only itself."""
        lib = "[package]\nname = '{}'\nversion = '0.1.0'\n"
        files = {
            "Cargo.toml": "[workspace]\nmembers = ['serde', 'test_suite']\n",
            "serde/Cargo.toml": lib.format("serde"),
            "serde/src/lib.rs": "",
            "test_suite/Cargo.toml": lib.format("test_suite"),
            "test_suite/tests/test_de.rs": "#[test]\nfn de() { assert!(true); }\n",
            **github_job(
                "ubuntu-latest", "cd test_suite && cargo test", "cd test_suite && cargo clippy -- -D warnings"
            ),
        }
        self.assertEqual(run_check(tests_run, files).status, Status.PASS)
        self.assertIn("serde: no static analyzer runs", run_check(static_analysis, files).message)
        # serde owns no tests of its own: the message says whose they are (#230).
        self.assertIn(
            "serde: #[test] functions: 1 file in test_suite, run by cargo test", run_check(tests_run, files).message
        )


class TestUnitCreditTests(unittest.TestCase):
    """A test unit counts for its path dependencies and enclosing unit, or for every unit if neither (upstream #230)."""

    def test_a_test_crate_counts_for_the_crates_it_depends_on(self) -> None:
        """A test crate's tests count for the crates it depends on by path, not others, benchmarks included (tokio)."""
        lib = "[package]\nname = '{}'\nversion = '0.1.0'\n"
        files = {
            "Cargo.toml": "[workspace]\nmembers = ['tokio', 'benches', 'other', 'tests-integration']\n",
            **{f"{name}/Cargo.toml": lib.format(name) for name in ("tokio", "benches", "other")},
            **{f"{name}/src/lib.rs": "" for name in ("tokio", "benches", "other")},
            "tests-integration/Cargo.toml": lib.format("ti") + "\n[dependencies]\ntokio = { path = '../tokio' }\n",
            "tests-integration/tests/a.rs": "#[test]\nfn a() { assert!(true); }\n",
            **github_job("ubuntu-latest", "cargo test --workspace"),
        }
        places = {place.unit: place.result.status for place in run_check(tests_run, files).places}
        expected = {
            "tokio": Status.PASS,
            "benches": Status.FAIL,
            "other": Status.FAIL,
            "tests-integration": Status.PASS,
        }
        self.assertEqual(places, expected)

    def test_a_test_project_inside_a_unit_counts_for_that_unit(self) -> None:
        """A test project inside a unit tests that unit, not the root (hledger-web)."""
        files = {
            "app.cabal": "name: app\n",
            "static/root.js": "",
            "web/web.cabal": "name: web\n",
            "web/static/app.js": "",
            "web/test/browser/package.json": json.dumps({"name": "e2e", "devDependencies": {"@playwright/test": "1"}}),
            "web/test/browser/a.spec.js": "test('a', () => { expect(1).toBe(1) })\n",
        }
        self.assertEqual(_root_unit_tests(files, "JavaScript"), ())


class TestsCountedPerUnitTests(unittest.TestCase):
    def test_a_unit_reports_only_the_test_files_it_owns(self) -> None:
        """A child package's test files are its own, not the root's (bloc); see also `TestUnitCreditTests`."""
        dart = {
            "tool/gen.dart": "void main() { assert true; }\n",
            "packages/a/pubspec.yaml": "name: a\nenvironment:\n  sdk: ^3.5.0\n",
            "packages/a/lib/a.dart": "",
            "packages/a/test/a_test.dart": DART_TEST,
        }
        self.assertEqual(_root_unit_tests(dart, "Dart"), ())


class JobAttributionTests(unittest.TestCase):
    def test_a_job_is_c_cxx_only_when_it_compiles_c_or_cxx(self) -> None:
        """A job is C/C++ only when it compiles C/C++; `make lint` in a Python project is not (devenv, dbt-utils)."""
        cases = (
            {**PYTHON, **github_job("ubuntu-latest", "make lint")},
            {**RUST, "flake.nix": DEV_SHELL_FLAKE, **github_job("ubuntu-latest", "devenv shell -- cargo test")},
            {**JAVA, **github_steps("uses: actions/setup-java@v4", "run: mvn test")},
        )
        for files in cases:
            job = _job(files)
            with self.subTest(workflow=files[GITHUB_WORKFLOW]):
                self.assertFalse({"C", "C++"} & job.ecosystems)
                self.assertEqual(job.compilers, frozenset())
        # A job that only checks the project out builds nothing at all, so it is no job (#489).
        self.assertEqual(ci_jobs({**PYTHON, **github_steps("uses: actions/checkout@v4")}), ())

    def test_a_clang_job_installing_gcc_multilib_is_clang_only(self) -> None:
        """CC=clang with gcc-multilib installed builds with clang only, so gcc gets no sanitizer credit (h3)."""
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": CLANG_MULTILIB}})}
        job = _job({"CMakeLists.txt": "project(h C)\n", "src/h.c": "", **workflow})
        self.assertEqual(job.compilers, frozenset({"clang"}))
