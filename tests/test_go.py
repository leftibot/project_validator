"""The Go profile's rules, judged by the generic checks in every Go project layout."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.compiler_warnings import compiler_warnings
from emptyproof.checks.coverage import coverage
from emptyproof.checks.function_limits import function_limits
from emptyproof.checks.hardening import hardening
from emptyproof.checks.platform_matrix import platform_matrix
from emptyproof.checks.static_analysis import static_analysis
from emptyproof.checks.tests_run import tests_run
from emptyproof.checks.vcs_ignore import vcs_ignore
from emptyproof.core import Check, Result, Status
from emptyproof.ecosystems.go import GO
from emptyproof.facts.structure import BuildFile
from tests.support import GITHUB_WORKFLOW, ci, make_context, run_as, temp_project

TEST_FILE = {"app_test.go": 'package app\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) { t.Helper() }\n'}
FUNLEN_CONFIG = {".golangci.yml": "linters:\n  enable:\n    - funlen\n"}


class GoTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_as(self, selected, files, GO)

    def test_formatting_is_enforced_by_any_gofmt_style_tool(self) -> None:
        for command in ('test -z "$(gofmt -l .)"', "gofumpt -l .", "goimports -l .", "golangci-lint fmt --diff"):
            with self.subTest(command=command):
                self.assertEqual(self._run(code_formatting, ci(command)).status, Status.PASS)
        self.assertEqual(self._run(code_formatting, ci("golangci-lint run")).status, Status.FAIL)
        self.assertEqual(self._run(code_formatting, ci("gofmt -w . && go fmt ./...")).status, Status.FAIL)

    def test_the_go_linters_are_static_analysis_too(self) -> None:
        """go vet and staticcheck, alone or in golangci-lint's defaults, count for warnings and analysis (#248)."""
        for command, tool in (
            ("staticcheck ./...", "staticcheck"),
            ("go vet ./...", "go vet"),
            ("golangci-lint run", "golangci-lint"),
        ):
            with self.subTest(command=command):
                self.assertEqual(self._run(static_analysis, ci(command)), Result.passed(f"{tool} runs"))
        action = {
            GITHUB_WORKFLOW: "jobs:\n  s:\n    runs-on: ubuntu-latest\n"
            "    steps:\n      - uses: dominikh/staticcheck-action@v1\n"
        }
        self.assertEqual(self._run(static_analysis, action), Result.passed("staticcheck runs"))

    def test_go_run_launches_the_program_its_package_names(self) -> None:
        pinned = ci("go run github.com/golangci/golangci-lint/v2/cmd/golangci-lint@v2.6.1 run ./...")
        config = {".golangci.yml": "linters:\n  enable: [revive]\n"}
        self.assertEqual(
            self._run(static_analysis, {**config, **pinned}), Result.passed("golangci-lint (.golangci.yml) runs")
        )
        # The project's own code (`go run .`) is no tool.
        self.assertEqual(self._run(static_analysis, {**config, **ci("go run . lint", "go run")}).status, Status.FAIL)

    def test_golangci_lint_runs_the_formatters_its_configuration_enables(self) -> None:
        action = {
            GITHUB_WORKFLOW: json.dumps(
                {
                    "jobs": {
                        "lint": {"runs-on": "ubuntu-latest", "steps": [{"uses": "golangci/golangci-lint-action@v8"}]}
                    }
                }
            )
        }
        for config, text in (
            (".golangci.yml", "version: '2'\nformatters:\n  enable: [gofumpt, goimports]\n"),
            (".golangci.toml", "[linters]\nenable = ['gofmt']\n"),
            (".golangci.json", '{"formatters": {"enable": ["gci"]}}'),
        ):
            with self.subTest(config=config):
                result = self._run(code_formatting, {config: text, **action})
                self.assertEqual(result, Result.passed("CI enforces the gofmt style"))
        linters_only = {".golangci.yml": "linters:\n  enable: [govet]\n", **action}
        self.assertEqual(self._run(code_formatting, linters_only).status, Status.FAIL)
        broken = {".golangci.yml": "formatters: [", **action}
        self.assertEqual(self._run(code_formatting, broken).status, Status.UNKNOWN)

    def test_golangci_lint_runs_both_required_linters(self) -> None:
        result = self._run(compiler_warnings, ci("golangci-lint run ./..."))
        self.assertEqual(result, Result.passed("strict Go linters are enabled: go vet, staticcheck"))

    def test_golangci_lint_configuration_can_turn_the_required_linters_off(self) -> None:
        run = ci("golangci-lint run ./...")
        both = Result.passed("strict Go linters are enabled: go vet, staticcheck")
        none = (Status.FAIL, "no Go linters found; enable at least go vet, staticcheck")
        cases = (
            ("linters:\n  disable: [staticcheck]\n", (Status.WARN, "missing Go linters: staticcheck")),
            ("linters:\n  disable: [govet, staticcheck]\n", none),
            ("linters:\n  disable-all: true\n", none),
            ("version: '2'\nlinters:\n  default: none\n", none),
            (
                "linters:\n  disable-all: true\n  enable: [staticcheck]\n",
                (Status.FAIL, "the core of the Go linters is missing: go vet"),
            ),
        )
        for config, expected in cases:
            with self.subTest(config=config):
                result = self._run(compiler_warnings, {".golangci.yml": config, **run})
                self.assertEqual((result.status, result.message), expected)
        for config in (
            "linters:\n  disable: [errcheck]\n",
            "linters:\n  disable-all: false\n",
            "version: '2'\nlinters:\n  default: standard\n",
            "linters:\n  disable-all: true\n  enable-all: true\n",
            "linters:\n  disable-all: true\n  enable: [govet, staticcheck]\n",
        ):
            with self.subTest(config=config):
                self.assertEqual(self._run(compiler_warnings, {".golangci.yml": config, **run}), both)

    def test_go_vet_alone_is_not_enough(self) -> None:
        result = self._run(compiler_warnings, ci("go vet ./..."))
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.message, "missing Go linters: staticcheck")

    def test_coverage_needs_a_cover_flag(self) -> None:
        self.assertEqual(self._run(coverage, ci("go test ./...")).status, Status.FAIL)
        result = self._run(coverage, ci("go test -covermode=atomic ./..."))
        self.assertEqual(
            (result.status, result.message),
            (
                Status.FAIL,
                "statement coverage is reported with go test -cover, but no threshold fails CI when it falls",
            ),
        )

    def test_tests_are_test_functions_in_test_files(self) -> None:
        self.assertEqual(self._run(tests_run, {"app_test.go": "package app\n"}).status, Status.FAIL)
        self.assertEqual(
            self._run(tests_run, {"app.go": "func TestAdd(t *testing.T) { t.Helper() }\n"}).status, Status.FAIL
        )
        result = self._run(tests_run, TEST_FILE)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("no CI configuration runs go test", result.message)
        self.assertEqual(self._run(tests_run, {**TEST_FILE, **ci("gotestsum ./...")}).status, Status.PASS)

    def test_programs_must_be_position_independent_executables(self) -> None:
        self.assertEqual(self._run(hardening, ci("go build ./...")).status, Status.FAIL)
        for build in ("go build -buildmode=pie ./...", "GOFLAGS: -buildmode=pie"):
            with self.subTest(build):
                result = self._run(hardening, ci(build))
                self.assertEqual(result, Result.passed("hardening options are enabled: -buildmode=pie"))
        goreleaser = {".goreleaser.yaml": "builds:\n  - buildmode: pie\n"}
        self.assertEqual(self._run(hardening, goreleaser).status, Status.PASS)

    def test_a_library_builds_no_binary_to_harden(self) -> None:
        result = self._run(hardening, {"main.go": "package app\n", "cmd/tool/main_test.go": "package main\n"})
        self.assertEqual(result.status, Status.SKIP)
        self.assertIn("no Go program", result.message)

    # Vulnerability scans and security lints are not binary hardening.
    def test_govulncheck_and_gosec_are_not_hardening(self) -> None:
        self.assertEqual(self._run(hardening, ci("govulncheck ./...", "gosec ./...")).status, Status.FAIL)

    def test_funlen_limits_functions_when_golangci_lint_runs(self) -> None:
        result = self._run(function_limits, {**FUNLEN_CONFIG, **ci("golangci-lint run")})
        self.assertEqual(
            result, Result.passed("function length is limited with golangci-lint's funlen (.golangci.yml)")
        )
        for config in ("linters:\n  enable-all: true\n", "version: '2'\nlinters:\n  default: all\n"):
            with self.subTest(config=config):
                files = {".golangci.yml": config, **ci("golangci-lint run")}
                self.assertEqual(self._run(function_limits, files).status, Status.PASS)

    def test_funlen_without_golangci_lint_in_ci_warns(self) -> None:
        result = self._run(function_limits, FUNLEN_CONFIG)
        self.assertEqual(
            result.message, ".golangci.yml limits function length, but CI does not run golangci-lint's funlen"
        )

    def test_without_funlen_or_lizard_function_length_is_not_limited(self) -> None:
        expected = Result.failed(
            "CI runs golangci-lint, but its funlen rule is off or has no limit; set funlen enabled in .golangci.yml",
            "set funlen enabled in .golangci.yml",
        )
        self.assertEqual(self._run(function_limits, ci("golangci-lint run")), expected)
        disabled = {".golangci.yml": "linters:\n  enable-all: true\n  disable: [funlen]\n", **ci("golangci-lint run")}
        self.assertEqual(self._run(function_limits, disabled), expected)

    def test_test_binaries_and_profiles_must_be_ignored(self) -> None:
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "*.test\n"}).status, Status.PASS)
        self.assertEqual(self._run(vcs_ignore, {".gitignore": "node_modules/\n"}).status, Status.WARN)

    def test_the_platform_matrix_counts_go_versions(self) -> None:
        files = {
            GITHUB_WORKFLOW: """\
                jobs:
                  test:
                    runs-on: ${{ matrix.os }}
                    strategy:
                      matrix:
                        os: [ubuntu-latest, windows-latest]
                        go: ["1.22", "1.23"]
                    steps:
                      - uses: actions/setup-go@v5
                        with:
                          go-version: ${{ matrix.go }}
                """
        }
        result = self._run(platform_matrix, files)
        self.assertIn("2 Go versions (1.22, 1.23)", result.message)


class GosecExclusionTests(unittest.TestCase):
    def test_only_a_rule_dropping_every_finding_in_every_file_excludes_gosec(self) -> None:
        from emptyproof.ecosystems.go import _drops_all

        sources = ["a.go", "cmd/b.go"]
        self.assertTrue(_drops_all({"linters": ["gosec"]}, "gosec", sources))
        self.assertTrue(_drops_all({"linters": ["gosec"], "path": r"\.go$"}, "gosec", sources))
        self.assertFalse(_drops_all({"linters": ["gosec"], "path": "^cmd/"}, "gosec", sources))
        self.assertFalse(_drops_all({"linters": ["gosec"], "text": "G104"}, "gosec", sources))
        self.assertFalse(_drops_all({"linters": ["errcheck"]}, "gosec", sources))
        self.assertFalse(_drops_all({"linters": ["gosec"], "path": "("}, "gosec", sources))


_HUGO_MODULE = {
    "hugo.toml": 'baseURL = "https://example.org/"\ntitle = "x"\n',
    "content/_index.md": "# Hi\n",
    "layouts/index.html": "<html></html>\n",
    "go.mod": "module example.org/site\n\ngo 1.22\n\nrequire github.com/found-empty/theme v0.1.0\n",
    "go.sum": "github.com/found-empty/theme v0.1.0 h1:x=\n",
}


class GoCodeTests(unittest.TestCase):
    def test_a_module_with_no_go_code_is_no_go_project(self) -> None:
        """Upstream #980: a Hugo Module's go.mod and go.sum name the site's dependencies, and build no Go."""
        for files, go in ((_HUGO_MODULE, False), ({**_HUGO_MODULE, "tools/gen.go": "package main\n"}, True)):
            with self.subTest(go=go), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertEqual("Go modules" in structure.build_systems, go)
                self.assertEqual("Go" in structure.languages, go)

    def test_a_module_below_with_no_go_code_is_not_go_beside_one_with_code(self) -> None:
        """Upstream #980: the code a go.mod needs is in its own directory or below, not anywhere in the project."""
        files = {"go.mod": "module example.org/app\n", "main.go": "package main\n"}
        files |= {f"site/{name}": text for name, text in _HUGO_MODULE.items()}
        with temp_project(files) as root:
            found = make_context(root).facts.of(BuildFile)
        self.assertEqual(sorted(fact.origin.path for fact in found if fact.build_system == "Go modules"), ["go.mod"])
