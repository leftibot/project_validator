"""Expected failures for message bugs the corpus audit found (upstream #219, #229, #231, #234, #249, #250).

Each test asserts the correct wording; when the bug is fixed it passes unexpectedly and its decorator goes."""

from __future__ import annotations

import json
import re
import unittest
from collections.abc import Mapping

from emptyproof.checks.action_pinning import action_pinning
from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.compiler_extensions import compiler_extensions
from emptyproof.checks.compiler_warnings import compiler_warnings
from emptyproof.checks.data_wellformed import data_wellformed
from emptyproof.checks.function_limits import function_limits
from emptyproof.checks.security_scanning import security_scanning
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.checks.tests_run import tests_run
from emptyproof.checks.vcs_ignore import vcs_ignore
from emptyproof.core import Check, Status
from tests.support import GITHUB_WORKFLOW, github_job, github_steps, run_check

RUNS = github_job  # a GitHub workflow with one job that runs the steps given

# actions/checkout's test.yml: a three-OS matrix job using the repository's own action, unreadable here.
MATRIX_LOCAL_ACTION = {
    GITHUB_WORKFLOW: json.dumps(
        {
            "jobs": {
                "test": {
                    "runs-on": "${{ matrix.os }}",
                    "strategy": {"matrix": {"os": ["ubuntu-latest", "macos-latest", "windows-latest"]}},
                    "steps": [{"uses": "actions/checkout@v4"}, {"uses": "./"}, {"run": "shellcheck x.sh"}],
                }
            }
        }
    ),
    "x.sh": "#!/bin/sh\n",
    "src/a.py": "",
}
# A MakeMaker distribution (mojo, perl-code-tidyall, Dist-Zilla) that does not ignore Devel::Cover's cover_db.
PERL_DISTRIBUTION = {
    "Makefile.PL": "use ExtUtils::MakeMaker;\nWriteMakefile(NAME => 'Shop');\n",
    "lib/Shop.pm": "package Shop;\n1;\n",
    ".gitignore": "blib/\nMYMETA.*\n",
}
LANGUAGE_PREFIX = re.compile(r"^[\w+#/ ]+?(?P<unit> in \S+)?: ")

CMAKE_TESTS = {
    "CMakeLists.txt": (
        "cmake_minimum_required(VERSION 3.21)\nproject(p LANGUAGES CXX)\ninclude(CTest)\nadd_test(NAME t COMMAND t)\n"
    ),
    "src/a.cpp": "",
}
NOTEBOOK = json.dumps({"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5})
# (name, files, what the message must say, what it must not say) for tests-run.
TESTS_RUN_WORDING = (
    ("ctest", {**CMAKE_TESTS, **RUNS("ubuntu-latest", "ctest --test-dir build")}, "ctest", ""),
    (
        "mkdocs",
        {"mkdocs.yml": "site_name: x\n", "docs/index.md": "# x\n", **RUNS("ubuntu-latest", "mkdocs build")},
        "MkDocs build",
        "tests found",
    ),
    ("jekyll", {"_config.yml": "theme: jekyll-theme-slate\n", "index.md": "# a\n"}, "", "tests found"),
    ("notebook", {"analysis/a.ipynb": NOTEBOOK}, "notebook", "tests found"),
)

HELM_CHART = {
    "charts/shop/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 0.1.0\n",
    "charts/shop/values.yaml": "a: 1\n",
}
TEMPLATES = {f"charts/shop/templates/{name}.yaml": "apiVersion: v1\nkind: {{ .Kind }}\n" for name in ("a", "b", "c")}
# A project whose only file of a format is test data, from which the format is still detected.
TEST_DATA_ONLY = {
    "XML": {"tests/fixtures/a.xml": "<a/>"},
    "TOML": {"tests/invalid/a.toml": "a = [1,,]\n"},
    "Dockerfile": {"test/Dockerfile.debian": "FROM debian\n"},
    "Jupyter": {"test/ipynb/simple.ipynb": NOTEBOOK},
}

GO_MODULE = {"go.mod": "module x\n\ngo 1.22\n", "a.go": "package x\n"}
GOLANGCI = RUNS("ubuntu-latest", "golangci-lint run")
GOLANGCI_DEFAULT_NONE = {".golangci.yml": "version: '2'\nlinters:\n  default: none\n  enable:\n    - govet\n"}
JAVA = {"src/main/java/A.java": "class A {}\n"}
# spring-petclinic's Checkstyle: bound to check, with a configuration whose one module flags http:// URLs.
NOHTTP_CHECKSTYLE = {
    "pom.xml": (
        "<project><build><plugins><plugin><artifactId>maven-checkstyle-plugin</artifactId>"
        "<executions><execution><goals><goal>check</goal></goals><configuration>"
        "<configLocation>src/checkstyle/nohttp-checkstyle.xml</configLocation>"
        "</configuration></execution></executions></plugin></plugins></build></project>"
    ),
    "src/checkstyle/nohttp-checkstyle.xml": (
        '<module name="com.puppycrawl.tools.checkstyle.Checker">\n'
        '  <module name="io.spring.nohttp.checkstyle.check.NoHttpCheck"/>\n</module>\n'
    ),
    **RUNS("ubuntu-latest", "./mvnw -B verify"),
}
C_PROJECT = {"CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(p LANGUAGES C)\n", "src/a.c": ""}
# uber/h3's .clang-tidy: the threshold is an option of the disabled google- alias; the check is not enabled.
H3_CLANG_TIDY = (
    "Checks: 'clang-diagnostic-*,clang-analyzer-*'\nCheckOptions:\n"
    "  - key: google-readability-function-size.StatementThreshold\n    value: '800'\n"
)
# (name, files, the host tool the message should name) for function-limits: the rule is not enabled in any.
RULE_NOT_ENABLED = (
    (
        "eslint",
        {
            "package.json": '{"name": "x"}',
            "src/a.js": "",
            "eslint.config.js": "export default [];\n",
            **RUNS("ubuntu-latest", "npx eslint ."),
        },
        "eslint",
    ),
    (
        "golangci enable list",
        {**GO_MODULE, ".golangci.yml": "linters:\n  enable:\n    - revive\n", **GOLANGCI},
        "golangci-lint",
    ),
    (
        "golangci disable",
        {**GO_MODULE, ".golangci.yml": "linters:\n  enable-all: true\n  disable:\n    - funlen\n", **GOLANGCI},
        "golangci-lint",
    ),
    ("checkstyle", {**JAVA, **NOHTTP_CHECKSTYLE}, "Checkstyle"),
    (
        "clang-tidy -checks",
        {
            **C_PROJECT,
            **RUNS(
                "ubuntu-latest",
                "clang-tidy -checks='readability-inconsistent-declaration-parameter' src/*.c -- -std=c99",
            ),
        },
        "clang-tidy",
    ),
    (
        "clang-tidy alias option",
        {**C_PROJECT, ".clang-tidy": H3_CLANG_TIDY, **RUNS("ubuntu-latest", "run-clang-tidy -p build")},
        "clang-tidy",
    ),
)

RACKET = {"info.rkt": "#lang info\n", "main.rkt": "#lang racket\n", **RUNS("ubuntu-latest", "raco test .")}
REUSABLE_WORKFLOW = {
    GITHUB_WORKFLOW: (
        "jobs:\n  terraform-module:\n    uses: cloudposse/.github/.github/workflows/shared-terraform-module.yml@main\n"
    ),
    "main.tf": "",
}

# protovalidate's .golangci.yml: gosec enabled by enable-all, then excluded for the path every Go file is under.
GOSEC_EXCLUDED = (
    "linters:\n  enable-all: true\nissues:\n  exclude-rules:\n    - path: .\n      linters:\n        - gosec\n"
)
# (name, check, files) whose tool is claimed from a file's existence, not from the section that would enable it.
CLAIMED_FROM_A_FILE = (
    (
        "buf.yaml without lint",
        static_analysis,
        {
            "proto/a.proto": 'syntax = "proto3";\n',
            "buf.yaml": "version: v1\nbreaking:\n  use:\n    - WIRE\n",
            **RUNS("ubuntu-latest", "buf build"),
        },
    ),
    ("Checkstyle with only NoHttpCheck", static_analysis, {**JAVA, **NOHTTP_CHECKSTYLE}),
    (
        "golangci default none",
        compiler_warnings,
        {**GO_MODULE, **GOLANGCI_DEFAULT_NONE, **github_steps("uses: golangci/golangci-lint-action@v9")},
    ),
    (
        "gosec excluded for every path",
        security_scanning,
        {**GO_MODULE, ".golangci.yml": GOSEC_EXCLUDED, **GOLANGCI},
    ),
)


def _without_language(text: str) -> str:
    """`text` without the language in its "Language in unit: " prefix, so same-unit repeats compare equal."""
    return LANGUAGE_PREFIX.sub(lambda match: f"{match['unit'] or ''}: ".lstrip(), text, count=1)


def _repeated(check: Check, files: Mapping[str, str]) -> list[str]:
    """The clauses and details of `check` in `files` that are said more than once (the language left aside)."""
    result = run_check(check, files)
    texts = [_without_language(text) for text in (*result.message.split("; "), *result.details)]
    return sorted({text for text in texts if texts.count(text) > 1})


class RepeatedDetailTests(unittest.TestCase):
    def test_each_unread_subject_and_each_clause_is_said_once(self) -> None:
        """An unread local action is one detail, not one per OS (actions/checkout); cover_db is one clause (mojo)."""
        cases = (
            ("matrix OS", static_analysis, MATRIX_LOCAL_ACTION),
            ("Perl distribution", vcs_ignore, PERL_DISTRIBUTION),
        )
        for name, check, files in cases:
            with self.subTest(name):
                self.assertEqual(_repeated(check, files), [])


class TestsRunWordingTests(unittest.TestCase):
    def test_the_message_says_what_was_found_and_that_ci_runs_it(self) -> None:
        """A pass names the runner CI uses (fmt: ctest); site configuration and notebooks are not tests (monolog)."""
        for name, files, says, never_says in TESTS_RUN_WORDING:
            with self.subTest(name):
                message = run_check(tests_run, files).message
                if says:
                    self.assertIn(says, message)
                if never_says:
                    self.assertNotIn(never_says, message)


class DataWellformedSummaryTests(unittest.TestCase):
    def test_a_pass_summarises_and_agrees_with_the_detection(self) -> None:
        """Chart templates are counted, not listed (helm-charts); test data alone is not "no XML file" (pandoc)."""
        with self.subTest("templates"):
            details = run_check(data_wellformed, {**HELM_CHART, **TEMPLATES}).details
            listed = [detail for detail in details if any(path in detail for path in TEMPLATES)]
            self.assertEqual(listed, [])
        for format_, files in TEST_DATA_ONLY.items():
            with self.subTest(format_):
                message = run_check(data_wellformed, {**files, "src/a.py": ""}).message
                self.assertNotIn(f"no {format_} file to parse", message)


class FunctionLimitsWordingTests(unittest.TestCase):
    def test_a_rule_that_is_not_enabled_is_not_said_to_run(self) -> None:
        """When the host tool runs without the length rule, the message says the rule is not enabled (cli/cli, h3)."""
        for name, files, host in RULE_NOT_ENABLED:
            with self.subTest(name):
                result = run_check(function_limits, files)
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(host, result.message)
                self.assertNotRegex(result.message, r"CI runs .+, but without a function length limit")


class SmallMessageTests(unittest.TestCase):
    def test_the_fact_found_the_hint_and_the_kind_of_reference_are_right(self) -> None:
        """cxx-extensions prints the c_std found (dbus-broker); the raco fmt hint names a command; a job `uses:` is a
        reusable workflow (terraform-null-label)."""
        with self.subTest("c_std"):
            meson = {"meson.build": "project('x', 'c', default_options: ['c_std=c11'])\n", "a.c": ""}
            self.assertIn("c_std=c11", run_check(compiler_extensions, meson).message)
        with self.subTest("raco fmt"):
            hints = [detail for detail in run_check(code_formatting, RACKET).details if detail.startswith("consider")]
            self.assertTrue(hints and "raco fmt" in hints[0], hints)
        with self.subTest("reusable workflow"):
            self.assertIn("reusable workflow", run_check(action_pinning, REUSABLE_WORKFLOW).message)


class ConfiguredClaimTests(unittest.TestCase):
    def test_a_tool_is_credited_only_when_its_section_enables_it(self) -> None:
        """A tool counts only when its section enables it: buf, Checkstyle, staticcheck, gosec (cli/cli)."""
        for name, check, files in CLAIMED_FROM_A_FILE:
            with self.subTest(name):
                result = run_check(check, files)
                self.assertNotEqual(result.status, Status.PASS, result)
                self.assertNotIn("is configured", result.message)
