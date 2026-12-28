from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.security_scanning import security_scanning
from project_validator.core import Result, Status
from project_validator.facts import Facts
from project_validator.facts.security import SCANS, SECURITY
from project_validator.policy.security import judge_security
from project_validator.questions.tooling import tool_answer
from project_validator.tools.scanners import SEMGREP_LANGUAGES, multi_language_scanners
from tests.layouts.model import ProjectLayout
from tests.support import (
    BARE_PROJECT,
    GITHUB_WORKFLOW,
    PROJECT_LAYOUTS,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    c_family_layouts_built_with,
    checked_with_steps,
    ci_running,
    github_job,
    make_context,
    run_in_every_layout,
    temp_project,
)

C_HINT = "consider running in CI: semgrep ci"
CODEQL = {"uses": "github/codeql-action/analyze@v3"}
UPLOAD = {"uses": "github/codeql-action/upload-sarif@v3", "with": {"sarif_file": "results.sarif"}}


def _layouts_of(*languages: str) -> tuple[ProjectLayout, ...]:
    wanted = frozenset(languages)
    return tuple(
        layout
        for layout in PROJECT_LAYOUTS
        if layout.languages == wanted or (not layout.languages and wanted <= layout.formats)
    )


def _steps(*steps: Mapping[str, object], on: tuple[str, ...] = ("pull_request",)) -> dict[str, str]:
    job = {"runs-on": "ubuntu-latest", "steps": list(steps)}
    return {GITHUB_WORKFLOW: json.dumps({"on": list(on), "jobs": {"scan": job}})}


def _runs(*commands: str) -> list[dict[str, str]]:
    return [{"run": command} for command in commands]


def _found(*tools: str) -> Result:
    return Result.passed(f"CI scans the code for security problems with {', '.join(tools)}")


class SecurityScanningTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(
            self, security_scanning, files, c_family_layouts_built_with(security_scanning, "CMake")
        )

    def test_applies_to_the_languages_its_scanners_handle(self) -> None:
        self.assertLessEqual({"C", "C++", "Python", "Go", "Rust"}, security_scanning.languages)

    def test_sarif_checked_on_pull_requests_is_a_weaker_run(self) -> None:
        """A SARIF upload fails only GitHub's code-scanning check, on new alerts above a threshold the repository's
        settings choose: weaker than a gate (#562)."""
        cases: tuple[tuple[str, tuple[Mapping[str, object], ...]], ...] = (
            ("CodeQL", (CODEQL,)),
            (
                "CodeQL",
                (
                    *_runs("codeql database analyze db --format=sarif-latest --output=r.sarif"),
                    *_runs("codeql github upload-results --sarif=r.sarif"),
                ),
            ),
            ("DevSkim", ({"uses": "microsoft/DevSkim-Action@v1"}, UPLOAD)),
            ("semgrep", (*_runs("semgrep scan --config auto --sarif --output results.sarif"), UPLOAD)),
        )
        for tool, steps in cases:
            with self.subTest(tool=tool, steps=steps):
                result = self._run(_steps(*steps))
                self.assertEqual((result.status, result.causes), (Status.WARN, ("alert-threshold",)), result)
                self.assertIn(f"{tool} runs, but fails only GitHub's code-scanning check", result.message)
                self.assertIn(C_HINT, result.details)

    def test_sarif_uploaded_only_after_merge_is_report_only(self) -> None:
        """No pull request run uploads it, so no code-scanning check reads it (#562)."""
        for on in (("push",), ("push", "schedule")):
            with self.subTest(on=on):
                result = self._run(_steps(CODEQL, on=on))
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn("CodeQL only uploads SARIF, from no pull request run", result.message)

    def test_scanners_that_exit_zero_without_an_upload_are_report_only(self) -> None:
        for tool, steps in (
            ("CodeQL", ({**CODEQL, "with": {"upload": "never"}},)),
            ("CodeQL", _runs("codeql database analyze db --format=sarif-latest --output=r.sarif")),
            ("semgrep", _runs("semgrep scan --config auto")),
            ("semgrep", _runs("semgrep --config p/ci .")),
            ("DevSkim", ({"uses": "microsoft/DevSkim-Action@v1"},)),
        ):
            with self.subTest(tool=tool, steps=steps):
                result = self._run(_steps(*steps))
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn(f"{tool} exits 0 whatever it finds", result.message)

    def test_gitlab_sast_is_report_only(self) -> None:
        """Blocking a merge on its findings needs GitLab's approval policies, set on the host (#562)."""
        for template in ("Security/SAST.gitlab-ci.yml", "Jobs/SAST.latest.gitlab-ci.yml"):
            with self.subTest(template=template):
                result = self._run({".gitlab-ci.yml": f"include:\n  - template: {template}\n"})
                self.assertEqual(result.status, Status.FAIL, result)
                self.assertIn("GitLab SAST only reports", result.message)

    def test_a_scanner_failing_the_job_itself_is_a_gate(self) -> None:
        for command in ("semgrep ci", "semgrep scan --config auto --error", "semgrep --config p/ci --error ."):
            with self.subTest(command=command):
                self.assertEqual(self._run(_steps(*_runs(command), CODEQL)), _found("semgrep"))

    def test_fails_without_ci(self) -> None:
        result = self._run(BARE_PROJECT)
        expected = (Status.FAIL, "no code security scanning found in what CI runs", (C_HINT,))
        self.assertEqual((result.status, result.message, result.details), expected)

    def test_passes_with_semgrep_in_every_layout_whose_languages_it_reads(self) -> None:
        # A language some scanner reads but semgrep does not (Dockerfile) is judged apart; one nothing scans
        # (Zig) is skipped, leaving the fixture's C++ to semgrep. zizmor's action scan is judged apart too.
        for layout in PROJECT_LAYOUTS:
            if "GitHub Action" in layout.formats:
                continue
            scanned_somehow = (layout.languages | layout.formats) & security_scanning.languages
            unread = scanned_somehow - SEMGREP_LANGUAGES
            with self.subTest(layout=layout.name):
                result = run_in_every_layout(self, security_scanning, WELL_CONFIGURED, (layout,))
                if unread:
                    self.assertNotEqual(result, _found("semgrep"))
                    self.assertIn("no code security scanning found in what CI runs", result.message)
                else:
                    # The layout's language beside the fixture's C++ labels the result (#738).
                    found = _found("semgrep")
                    self.assertEqual(result.status, found.status)
                    self.assertTrue(result.message.endswith(found.message), result.message)

    def test_the_scanners_read_their_languages_only(self) -> None:
        self.assertEqual([tool.name for tool in multi_language_scanners(frozenset({"Lua"}))], ["semgrep"])
        self.assertEqual(
            [tool.name for tool in multi_language_scanners(frozenset({"PHP"}))], ["GitLab SAST", "semgrep", "DevSkim"]
        )
        self.assertEqual(multi_language_scanners(frozenset({"Erlang", "Fortran"})), ())
        for tool in multi_language_scanners(frozenset({"Python", "Lua"})):
            with self.subTest(tool=tool.name):
                self.assertEqual(
                    tool.languages, frozenset({"Python", "Lua"}) if tool.name == "semgrep" else frozenset({"Python"})
                )

    def test_semgrep_ci_from_any_ci_or_its_action_is_a_gate(self) -> None:
        for files in (github_job("x", "semgrep ci"), _steps({"uses": "returntocorp/semgrep-action@v1"})):
            with self.subTest(files=files):
                self.assertEqual(self._run(files), _found("semgrep"))

    def test_codeql_outside_ci_does_not_count(self) -> None:
        result = self._run({"CMakeLists.txt": "# uses: github/codeql-action/analyze@v3\n"})
        self.assertEqual(result.status, Status.FAIL)

    def test_what_ci_configuration_that_is_not_parsed_hides_is_an_error(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            with self.subTest(ci=provider):
                result = self._run(ci_running(provider, "ctest"))
                self.assertEqual(result.status, Status.UNKNOWN)

    def test_a_language_no_known_scanner_handles_is_skipped(self) -> None:
        answer = tool_answer(SECURITY, SCANS, "Lang", Facts(()), ())
        self.assertEqual(judge_security(answer, allow_unknown=False).status, Status.SKIP)


def _workspace(lints: str, members: tuple[str, ...] = ("a",)) -> dict[str, str]:
    """A Cargo workspace of `members` with `lints` in `[workspace.lints.rust]`."""
    listed = ", ".join(f'"{member}"' for member in members)
    return {"Cargo.toml": f"[workspace]\nmembers = [{listed}]\n\n[workspace.lints.rust]\n{lints}\n"}


def _crate(name: str, *, opts_in: bool) -> dict[str, str]:
    """A member crate `name`, which inherits the workspace's lints if it `opts_in`."""
    lints = "\n[lints]\nworkspace = true\n" if opts_in else ""
    return {f"{name}/Cargo.toml": f'[package]\nname = "{name}"\n{lints}', f"{name}/src/lib.rs": ""}


class SecurityLintTests(unittest.TestCase):
    def _run(self, files: dict[str, str], *languages: str) -> Result:
        layouts = _layouts_of(*languages)
        self.assertTrue(layouts, languages)
        return run_in_every_layout(self, security_scanning, files, layouts)

    def test_python_security_lints_in_any_spelling_count(self) -> None:
        ruff = github_job("x", "ruff check .")
        spellings = {
            "bandit": (github_job("x", "python -m bandit -r src"), "bandit"),
            "bandit action": (_steps({"uses": "PyCQA/bandit-action@v1"}), "bandit"),
            "pre-commit bandit": (
                {
                    ".pre-commit-config.yaml": "ci: {}\nrepos:\n  - repo: https://github.com/PyCQA/bandit\n"
                    "    hooks:\n      - id: bandit\n"
                },
                "bandit",
            ),
            "ruff --select": (github_job("x", "ruff check --select E,S ."), "ruff's bandit rules"),
            "ruff --extend-select": (github_job("x", "ruff check --extend-select=S603 ."), "ruff's bandit rules"),
            "pyproject select": (
                {"pyproject.toml": '[tool.ruff.lint]\nselect = ["E", "S"]\n', **ruff},
                "ruff's bandit rules",
            ),
            "pyproject ALL": (
                {"pyproject.toml": "[tool.ruff.lint]\nselect = ['ALL']\n", **ruff},
                "ruff's bandit rules",
            ),
            "ruff.toml extend-select": (
                {"ruff.toml": '[lint]\nextend-select = ["S"]\n', **ruff},
                "ruff's bandit rules",
            ),
        }
        for spelling, (files, tool) in spellings.items():
            with self.subTest(spelling):
                self.assertEqual(self._run(files, "Python"), _found(tool))

    def test_python_lints_without_security_rules_do_not_count(self) -> None:
        result = self._run(github_job("x", "pip install bandit ruff && ruff check --select SIM"), "Python")
        self.assertEqual(result.status, Status.FAIL)
        # A selection in settings counts where CI runs ruff check.
        self.assertEqual(
            self._run({"pyproject.toml": "[tool.ruff.lint]\nselect = ['S']\n"}, "Python").status, Status.FAIL
        )

    def test_forbidding_unsafe_rust_in_any_spelling_counts_where_cargo_builds(self) -> None:
        build = github_job("x", "cargo build")
        spellings = {
            "Cargo lints": {"Cargo.toml": '[lints.rust]\nunsafe_code = "forbid"\n'},
            "Cargo lint table": {"Cargo.toml": "[lints.rust]\nunsafe_code = { level = 'deny' }\n"},
            "workspace lints": {
                "Cargo.toml": "lints.workspace = true\n[package]\nname = 'app'\n[workspace]\n"
                "[workspace.lints.rust]\nunsafe_code = 'forbid'\n"
            },
            "crate attribute": {"src/main.rs": "#![forbid(unsafe_code)]\n"},
            "library attribute": {"src/lib.rs": "#![deny(missing_docs, unsafe_code)]\n"},
            "rustflags": {".cargo/config.toml": '[build]\nrustflags = ["-F", "unsafe_code"]\n'},
        }
        for spelling, files in spellings.items():
            with self.subTest(spelling):
                self.assertEqual(self._run({**files, **build}, "Rust"), _found("unsafe_code forbidden"))
        for command in ("cargo rustc -- --forbid unsafe_code", "RUSTFLAGS='-D unsafe_code' cargo test"):
            with self.subTest(command):
                self.assertEqual(self._run(github_job("x", command), "Rust"), _found("unsafe_code forbidden"))

    def test_workspace_lints_forbid_unsafe_code_only_in_the_crates_that_opt_in(self) -> None:
        """tauri-nextjs-template's `[workspace.lints]` reach no crate: none sets `lints.workspace = true` (#589)."""
        workspace = _workspace("unsafe_code = 'forbid'", members=("a", "b"))
        for opted_in, status in (((), Status.FAIL), (("a",), Status.FAIL), (("a", "b"), Status.PASS)):
            with self.subTest(opted_in=opted_in):
                crates = {**_crate("a", opts_in="a" in opted_in), **_crate("b", opts_in="b" in opted_in)}
                result = checked_with_steps(security_scanning, {**workspace, **crates}, "cargo build --workspace")
                self.assertEqual(result.status, status)
        # The dotted key in a crate that names its workspace.
        named = {
            "a/Cargo.toml": 'lints.workspace = true\n[package]\nname = "a"\nworkspace = ".."\n',
            "a/src/lib.rs": "",
        }
        files = {**_workspace("unsafe_code = 'forbid'"), **named}
        self.assertEqual(checked_with_steps(security_scanning, files, "cargo build").status, Status.PASS)
        nested = {**_workspace("unsafe_code = 'forbid'", members=("crates/a",)), **_crate("crates/a", opts_in=True)}
        self.assertEqual(checked_with_steps(security_scanning, nested, "cargo build").status, Status.PASS)

    def test_the_root_package_s_own_lints_cover_only_its_crate(self) -> None:
        """A root package's `[lints]` apply to it alone; members need `[workspace.lints]` (found in 40cef7d3)."""
        root = {
            "Cargo.toml": "[package]\nname = 'app'\n[workspace]\nmembers = ['a']\n"
            "[lints.rust]\nunsafe_code = 'forbid'\n",
            "src/main.rs": "",
        }
        result = checked_with_steps(
            security_scanning, {**root, **_crate("a", opts_in=False)}, "cargo build --workspace"
        )
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(checked_with_steps(security_scanning, root, "cargo build").status, Status.PASS)
        # A member under the root's src/ is its own crate, as Cargo's packages say, not the root's (#913).
        nested = {
            **root,
            "Cargo.toml": "[package]\nname = 'app'\n[workspace]\nmembers = ['src/tools/x']\n"
            "[lints.rust]\nunsafe_code = 'forbid'\n",
            "src/tools/x/Cargo.toml": "[package]\nname = 'x'\n",
            "src/tools/x/src/lib.rs": "",
        }
        result = checked_with_steps(security_scanning, nested, "cargo build --workspace")
        self.assertEqual(result.status, Status.FAIL, result)

    def test_cargo_configuration_or_a_crate_less_manifest_covers_the_build(self) -> None:
        """Root `.cargo/config.toml` rustflags forbid unsafe code build-wide; with no crate root found, the root's
        `[lints]` count for it (#913)."""
        forbid = {".cargo/config.toml": '[build]\nrustflags = ["-F", "unsafe_code"]\n'}
        member = {"Cargo.toml": "[workspace]\nmembers = ['a']\n", **_crate("a", opts_in=False)}
        rootless = {"Cargo.toml": "[package]\nname = 'app'\n[lints.rust]\nunsafe_code = 'forbid'\n"}
        member_only = {"Cargo.toml": "[workspace]\nmembers = ['a']\n", "a/Cargo.toml": "[package]\nname = 'a'\n"}
        lints = {"a/Cargo.toml": "[package]\nname = 'a'\n[lints.rust]\nunsafe_code = 'forbid'\n"}
        for files, status in (
            ({**member, **forbid}, Status.PASS),
            (rootless, Status.PASS),
            ({**member_only, **lints}, Status.FAIL),
        ):
            with self.subTest(files=sorted(files)):
                self.assertEqual(checked_with_steps(security_scanning, files, "cargo build").status, status)

    def test_a_crate_is_the_deepest_cargo_package_not_another_build_s_target(self) -> None:
        from project_validator.ecosystems.rust.lints import crate_of
        from tests.support import project_facts

        files = {
            "Cargo.toml": "[package]\nname = 'app'\n",
            "native/CMakeLists.txt": "project(n C)\nadd_library(n a.c)\n",
        }
        self.assertEqual(crate_of("native/src/x.rs", project_facts(files)), ".")

    def test_a_member_s_cargo_configuration_forbids_unsafe_code_for_runs_from_there(self) -> None:
        """`one/.cargo/config.toml` rustflags reach `one` only when cargo runs in one/ or below (#968)."""
        files = {
            "Cargo.toml": "[workspace]\nmembers = ['one']\n",
            "one/Cargo.toml": "[package]\nname = 'one'\n",
            "one/src/lib.rs": "",
            "one/.cargo/config.toml": '[build]\nrustflags = ["-F", "unsafe_code"]\n',
        }
        for line, status in (("cd one && cargo build", Status.PASS), ("cargo build", Status.FAIL)):
            with self.subTest(line=line):
                self.assertEqual(checked_with_steps(security_scanning, files, line).status, status)

    def test_module_level_or_allowed_unsafe_code_does_not_count(self) -> None:
        build = github_job("x", "cargo build")
        for files in (
            {"src/lib.rs": "#[forbid(unsafe_code)]\nmod safe {}\n", **build},
            {"Cargo.toml": "[lints.rust]\nunsafe_code = 'allow'\n", **build},
            {"Cargo.toml": "[lints.rust]\nunsafe_code = 'forbid'\n"},
            {".cargo/config.toml": '[build]\nrustflags = ["-D", "warnings"]\n', **build},
            {".cargo/config.toml": "[build\n", **build},
        ):
            with self.subTest(files=files):
                self.assertNotEqual(self._run(files, "Rust").status, Status.PASS)

    def test_go_security_lints(self) -> None:
        golangci = {".golangci.yml": "linters:\n  enable: [gosec]\n", **github_job("x", "golangci-lint run")}
        for files, tool in (
            (github_job("x", "gosec ./..."), "gosec"),
            (_steps({"uses": "securego/gosec@master"}), "gosec"),
            (golangci, "golangci-lint's gosec"),
            (
                {".golangci.yml": "linters:\n  default: all\n", **github_job("x", "golangci-lint run")},
                "golangci-lint's gosec",
            ),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(files, "Go"), _found(tool))
        without = {".golangci.yml": "linters:\n  enable: [revive]\n", **github_job("x", "golangci-lint run")}
        self.assertEqual(self._run(without, "Go").status, Status.FAIL)

    def test_each_language_is_judged_and_findings_are_labelled(self) -> None:
        result = self._run(github_job("x", "bandit -r python"), "C++", "Python")
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "C++: no code security scanning found in what CI runs; Python: CI scans the code for security "
            "problems with bandit",
        )

    def test_lints_of_several_languages_are_labelled(self) -> None:
        files = {
            "pyproject.toml": "",
            "app/__init__.py": "",
            "go.mod": "module example.com/app\n",
            "main.go": "package main\n",
            **github_job("x", "bandit -r app", "gosec ./..."),
        }
        with temp_project(files) as root:
            result = security_scanning.run(make_context(root))
        self.assertEqual(
            result,
            Result.passed(
                "Go: CI scans the code for security problems with gosec; "
                "Python: CI scans the code for security problems with bandit"
            ),
        )
