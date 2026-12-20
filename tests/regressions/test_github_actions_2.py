"""Expected failures for GitHub Actions reading bugs the corpus audit found (upstream #216 to #218, #220 to #222).

Each test asserts the correct behaviour; when the bug is fixed it passes unexpectedly and its decorator goes."""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.action_pinning import action_pinning
from project_validator.checks.ci_lint import ci_lint
from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Check, Result, Status
from project_validator.facts import CiJob
from tests.support import GITHUB_WORKFLOW, ci_jobs, make_context, run_check, temp_project

SHA = "17d859ba0a6af9ffcaac5c70608fed36ed33e32a"
LINUX = "ubuntu-latest"
SETUP_JAVA = "actions/setup-java@v4"
PYTHON_PROJECT = {"pyproject.toml": "[project]\nname = 'x'\n", "x.py": ""}
RUFF_HOOKS = (
    "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.12.0\n"
    "    hooks:\n      - id: ruff-format\n      - id: ruff\n"
)
PRE_COMMIT_CI_BADGE = (
    "# x\n\n[![pre-commit.ci status](https://results.pre-commit.ci/badge/github/o/r/main.svg)]"
    "(https://results.pre-commit.ci/latest/github/o/r/main)\n"
)


def _workflow(jobs: Mapping[str, object], path: str = GITHUB_WORKFLOW, **top: object) -> dict[str, str]:
    """A workflow at `path` of `jobs` (each its mapping), with `top`-level keys (`env`)."""
    return {path: json.dumps({"jobs": jobs, **top})}


def _job(
    *steps: Mapping[str, object],
    runs_on: str = LINUX,
    name: str | None = None,
    matrix: Mapping[str, list[object]] | None = None,
) -> dict[str, object]:
    """A job running `steps` on `runs_on`, with a `name` and a `matrix` when given."""
    job: dict[str, object] = {"runs-on": runs_on, "steps": list(steps)}
    if name is not None:
        job["name"] = name
    if matrix is not None:
        job["strategy"] = {"matrix": dict(matrix)}
    return job


def _setup(action: str, inputs: Mapping[str, str]) -> dict[str, object]:
    return {"uses": action, "with": dict(inputs)}


def _versioned_jobs(action: str, name: str, run: str, *versions: str | None) -> dict[str, object]:
    """One job per version, each setting up `action` with `name: version` (none when None) and running `run`."""
    return {
        f"j{index}": _job(*([_setup(action, {name: version})] if version else []), {"run": run})
        for index, version in enumerate(versions)
    }


def _versions(files: Mapping[str, str], language: str) -> set[str]:
    """The versions of `language`'s toolchain the CI jobs of `files` run with, over every job."""
    return {found.version for job in ci_jobs(files) for found in job.toolchains if found.language == language}


def _labels(files: Mapping[str, str]) -> set[str]:
    """Every toolchain (`Rust 9.14.1`) and compiler (`gcc`) the CI jobs of `files` are seen running."""
    jobs = ci_jobs(files)
    return {str(found) for job in jobs for found in job.toolchains} | {name for job in jobs for name in job.compilers}


# Label -> (files, toolchain language, the version sets a correct reading may give).
SETUP_INPUTS: dict[str, tuple[dict[str, str], str, tuple[set[str], ...]]] = {
    "setup-dotnet with a dotnet-version block scalar": (
        _workflow({"b": _job(_setup("actions/setup-dotnet@v4", {"dotnet-version": "8.0.x\n9.0.x\n"}))}),
        ".NET SDK",
        ({"8.0.x", "9.0.x"},),
    ),
    "setup-java with a java-version block scalar": (
        _workflow({"b": _job(_setup(SETUP_JAVA, {"java-version": "11\n17\n21\n", "distribution": "temurin"}))}),
        "JDK",
        ({"11", "17", "21"},),
    ),
    "setup-node reading node-version-file: .tool-versions": (
        {
            **_workflow({"b": _job(_setup("actions/setup-node@v4", {"node-version-file": ".tool-versions"}))}),
            ".tool-versions": "nodejs 24.18.0\n",
        },
        "JavaScript runtime",
        ({"24.18.0"}, {"24"}),
    ),
    "pnpm/setup with runtime: node@<matrix version>": (
        _workflow(
            {
                "b": _job(
                    _setup("pnpm/setup@v3", {"runtime": "node@${{ matrix.node_version }}"}),
                    matrix={"node_version": [20, 22]},
                )
            }
        ),
        "JavaScript runtime",
        ({"20", "22"},),
    ),
}

# Label -> (files, a toolchain or compiler no job of the files runs).
FREE_TEXT_MATCHES: dict[str, tuple[dict[str, str], str]] = {
    "hledger: a cache key naming the GHC version": (
        _workflow(
            {"b": _job(_setup("actions/cache@v6", {"key": "${{ runner.os }}-hx-toolchain-${{ env.ghc }}"}))},
            env={"ghc": "9.14.1"},
        ),
        "Rust 9.14.1",
    ),
    "pydantic: the commit SHA of a check-python-version action": (
        _workflow({"b": _job({"uses": f"samuelcolvin/check-python-version@{SHA}"})}),
        "Python 17",
    ),
    "cowboy: setup-beam's 'latest' spec otp-version: '> 0'": (
        _workflow({"b": _job(_setup("erlef/setup-beam@v1", {"otp-version": "> 0"}), {"run": "make tests"})}),
        "BEAM OTP 0",
    ),
    "tinymist: a cross-linker variable is not a Nix system": (
        _workflow(
            {"b": _job({"run": "cargo test"}, runs_on="windows-latest")},
            env={"CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER": "aarch64-linux-gnu-gcc"},
        ),
        "Nix aarch64-linux",
    ),
    "tinymist: a cross-linker variable is not a gcc compiler": (
        _workflow(
            {"b": _job({"run": "cargo test"}, runs_on="windows-latest")},
            env={"CARGO_TARGET_ARM_UNKNOWN_LINUX_GNUEABIHF_LINKER": "arm-linux-gnueabihf-gcc"},
        ),
        "gcc",
    ),
    "ripgrep, bat: a cross-compiler package is not a Nix system": (
        _workflow({"b": _job({"run": "sudo apt-get -y install gcc-aarch64-linux-gnu"}, {"run": "cargo test"})}),
        "Nix aarch64-linux",
    ),
}
ECTO_TAG = _workflow(
    {
        "b": _job(
            {"run": "earthly -P --ci --build-arg ELIXIR_BASE=${{ matrix.elixirbase }} +integration-test"},
            matrix={"elixirbase": ["1.17.3-erlang-27.1-alpine-3.17.9"]},
        )
    }
)

# Label -> a workflow whose job names GitHub would render on one line without `${{ ... }}`.
RENDERED_NAMES: dict[str, dict[str, str]] = {
    "serde: a ternary on the matrix OS": _workflow(
        {
            "b": _job(
                {"run": "cargo test"},
                runs_on="${{ matrix.os }}-latest",
                name="Rust nightly${{matrix.os == 'windows' && ' (windows)' || ''}}",
                matrix={"os": ["ubuntu", "windows"]},
            )
        }
    ),
    "prettier: a ternary on an absent matrix key": _workflow(
        {
            "b": _job(
                {"run": "yarn test"},
                name="${{ matrix.FULL_TEST && '[Full Test] ' || '' }} Node.js ${{ matrix.node }}",
                matrix={"node": [24, 26]},
            )
        }
    ),
    "sinatra: a block scalar name": _workflow(
        {
            "b": _job(
                {"run": "bundle exec rake"},
                name="${{ matrix.ruby }}\n(Rack stable, Puma stable)\n",
                matrix={"ruby": ["3.3", "3.4"]},
            )
        }
    ),
}
MAGIT_USES_BLOCK = _workflow({"compile": {"uses": "emacscollective/workflows/.github/workflows/compile.yml@main\n"}})

PRE_COMMIT_RUNNERS: dict[str, dict[str, str]] = {
    "pre-commit.ci known by its README badge, no ci: section": {
        **PYTHON_PROJECT,
        ".pre-commit-config.yaml": RUFF_HOOKS,
        "README.md": PRE_COMMIT_CI_BADGE,
    },
    "j178/prek-action runs the hooks": {
        **PYTHON_PROJECT,
        ".pre-commit-config.yaml": RUFF_HOOKS,
        **_workflow({"lint": _job({"uses": f"j178/prek-action@{SHA}"})}),
    },
    # extra-args choose the refs by an expression; every hook still runs (#221, Bash-it).
    "j178/prek-action with refs chosen by an expression": {
        **PYTHON_PROJECT,
        ".pre-commit-config.yaml": RUFF_HOOKS,
        **_workflow(
            {
                "lint": _job(
                    {
                        "uses": f"j178/prek-action@{SHA}",
                        "with": {
                            "extra-args": "${{ github.event_name == 'pull_request' && format('--from-ref {0} "
                            "--to-ref {1}', github.event.pull_request.base.sha, github.event.pull_request.head.sha)"
                            " || '--last-commit' }}"
                        },
                    }
                )
            }
        ),
    },
}

# Label -> (project files, the jobs of its workflow, the version count the platform-matrix message must give).
VERSION_COUNTS: dict[str, tuple[dict[str, str], dict[str, object], str]] = {
    "devguide: 3 and 3.x are one CPython": (
        PYTHON_PROJECT,
        _versioned_jobs("actions/setup-python@v5", "python-version", "python -m pytest", "3", "3.x"),
        "1 Python version",
    ),
    "flask: an unpinned job adds no Python version": (
        PYTHON_PROJECT,
        _versioned_jobs("actions/setup-python@v5", "python-version", "python -m pytest", "3.12", None),
        "1 Python version",
    ),
    "flask: 3.14t is the free-threaded build, not 3.14": (
        PYTHON_PROJECT,
        _versioned_jobs("actions/setup-python@v5", "python-version", "python -m pytest", "3.14", "3.14t"),
        "2 Python versions (3.14, 3.14t)",
    ),
    "golangci-lint: 1.27 and 1.27.0 are one Go": (
        {"go.mod": "module x\n\ngo 1.27\n", "x.go": "package x\n"},
        _versioned_jobs("actions/setup-go@v5", "go-version", "go test ./...", "1.27", "1.27.0"),
        "1 Go version",
    ),
    "caddy: ~1.27 and ~1.27.0 are one Go": (
        {"go.mod": "module x\n\ngo 1.27\n", "x.go": "package x\n"},
        _versioned_jobs("actions/setup-go@v5", "go-version", "go test ./...", "~1.27", "~1.27.0"),
        "1 Go version",
    ),
    "Penlight: a job choosing no Lua adds no Lua version": (
        {"x-dev-1.rockspec": "", "src/x.lua": ""},
        _versioned_jobs("leafo/gh-actions-lua@v11", "luaVersion", "busted", "5.4", None),
        "1 Lua version",
    ),
    "metals: a job naming no JDK adds no JDK version": (
        {"pom.xml": "<project/>", "src/main/java/A.java": ""},
        _versioned_jobs(SETUP_JAVA, "java-version", "mvn test", "17", None),
        "1 JDK version",
    ),
}


class SetupActionVersionInputTests(unittest.TestCase):
    def test_every_version_a_setup_action_installs_is_a_toolchain(self) -> None:
        """Multi-line `*-version: |`, `node-version-file` and pnpm's `runtime: node@<v>` name toolchains (guava)."""
        for label, (files, language, acceptable) in SETUP_INPUTS.items():
            with self.subTest(label):
                self.assertIn(_versions(files, language), acceptable)


class CiLintUnknownTests(unittest.TestCase):
    def test_an_unread_reusable_workflow_leaves_ci_lint_unknown(self) -> None:
        """A ci-lint job calling another repository's reusable workflow leaves ci-lint unknown (opentelemetry-proto)."""
        files = _workflow(
            {"zizmor": {"uses": f"org/shared/.github/workflows/zizmor.yml@{SHA}"}}, path=".github/workflows/zizmor.yml"
        )
        result = run_check(ci_lint, files)
        self.assertEqual(result.status, Status.UNKNOWN, result)


class ToolchainFreeTextTests(unittest.TestCase):
    def test_toolchain_patterns_do_not_match_free_text(self) -> None:
        """Toolchains come from setup inputs or install commands, never free job text (pydantic: no Python 17)."""
        for label, (files, unwanted) in FREE_TEXT_MATCHES.items():
            with self.subTest(label):
                self.assertNotIn(unwanted, _labels(files))
        with self.subTest("ecto: a hexpm/elixir tag keeps its Elixir version"):
            labels = _labels(ECTO_TAG)
            if "BEAM OTP 27.1" in labels:
                self.assertIn("BEAM Elixir 1.17.3", labels)


class JobNameRenderingTests(unittest.TestCase):
    def test_job_and_action_names_are_rendered_as_github_shows_them(self) -> None:
        """Job names evaluate `${{ }}` with absent matrix keys empty and fold block scalars (serde, sinatra, magit)."""
        for label, files in RENDERED_NAMES.items():
            with self.subTest(label):
                for name in (job.name for job in ci_jobs(files)):
                    self.assertNotIn("${{", name)
                    self.assertNotIn("\n", name)
        with self.subTest("magit: uses: | block scalar"):
            for detail in run_check(action_pinning, MAGIT_USES_BLOCK).details:
                self.assertNotIn("\n", detail)


class PreCommitRunnerTests(unittest.TestCase):
    def test_pre_commit_ci_by_badge_and_prek_action_run_the_hooks(self) -> None:
        """pre-commit.ci (shown by a README badge) and prek-action run the hooks, enforcing formatting (pytest)."""
        for label, files in PRE_COMMIT_RUNNERS.items():
            with self.subTest(label):
                result = run_check(code_formatting, files)
                self.assertEqual(result.status, Status.PASS, result)


class ToolchainVersionCountingTests(unittest.TestCase):
    def test_versions_are_normalised_and_unpinned_jobs_not_counted(self) -> None:
        """Versions spelled two ways (3/3.x) count once; unpinned jobs add none; 3.14t stays distinct from 3.14."""
        for label, (project, jobs, expected) in VERSION_COUNTS.items():
            with self.subTest(label):
                result = run_check(platform_matrix, {**project, **_workflow(jobs)})
                self.assertIn(expected, result.message)


_PYTHON_TEST = {"tests/test_x.py": "def test_x():\n    assert True\n"}
_RACKET_PACKAGE = {"info.rkt": '#lang info\n(define collection "reb")\n', "main.rkt": "#lang racket\n(module+ test)\n"}
_TERRAFORM_HOOKS = {
    "main.tf": 'terraform {\n  required_version = ">= 1.0"\n}\n',
    ".pre-commit-config.yaml": (
        "repos:\n  - repo: https://github.com/antonbabenko/pre-commit-terraform\n    rev: v1.99.0\n"
        "    hooks:\n      - id: terraform_fmt\n"
    ),
}
# An action, the check it passes, the project and the step that uses it.
WRAPPER_ACTIONS: dict[str, tuple[Check, dict[str, str], dict[str, object]]] = {
    "flake8": (static_analysis, {**PYTHON_PROJECT, ".flake8": "[flake8]\n"}, _setup("py-actions/flake8@v2", {})),
    "shellcheck": (
        static_analysis,
        {"bin/run.sh": "#!/bin/sh\necho hi\n"},
        _setup("redhat-plumbers-in-action/differential-shellcheck@v5", {}),
    ),
    "xvfb": (
        tests_run,
        {**PYTHON_PROJECT, **_PYTHON_TEST},
        _setup("coactions/setup-xvfb@v1", {"run": "python -m pytest tests"}),
    ),
    "freebsd-vm": (
        tests_run,
        {**PYTHON_PROJECT, **_PYTHON_TEST},
        _setup("vmactions/freebsd-vm@v1", {"usesh": "true", "run": "pkg install -y python\npytest tests"}),
    ),
    "retry": (
        tests_run,
        {**PYTHON_PROJECT, **_PYTHON_TEST},
        _setup("nick-fields/retry@v3", {"max_attempts": "3", "command": "pytest tests"}),
    ),
    "racket-package-ci": (
        tests_run,
        _RACKET_PACKAGE,
        _setup("jackfirth/racket-package-ci-action@v0.1.4", {"name": "reb"}),
    ),
    "clowdhaus pre-commit": (
        code_formatting,
        _TERRAFORM_HOOKS,
        _setup("clowdhaus/terraform-composite-actions/pre-commit@v1.14.0", {"terraform-version": "1.9.0"}),
    ),
}


class WrapperActionTests(unittest.TestCase):
    """Actions that run a tool the validator knows (upstream #224)."""

    def _result(self, check: Check, files: Mapping[str, str]) -> Result:
        with temp_project(files) as root:
            return check.run(make_context(root))

    def test_a_job_in_a_bsd_virtual_machine_runs_on_that_system(self) -> None:
        """A vmactions BSD virtual machine job counts as that OS on the platform axis (upstream #224, tokio)."""
        build = "cmake -S . -B build -DCMAKE_CXX_COMPILER={}\ncmake --build build"
        vm = _setup("vmactions/freebsd-vm@v1", {"run": "pkg install -y cmake\n" + build.format("clang++")})
        files = {
            "CMakeLists.txt": "project(app CXX)\nadd_executable(app main.cpp)\n",
            "main.cpp": "int main() {}\n",
            **_workflow({"linux": _job({"run": build.format("g++")}), "bsd": _job(vm)}),
        }
        with temp_project(files) as root:
            context = make_context(root)
            self.assertEqual({job.os for job in context.facts.of(CiJob)}, {"linux", "freebsd"})
            result = platform_matrix.run(context)
        self.assertIn("2 OSes (freebsd, linux)", result.message)
        # A job naming no compiler builds with the system's own: clang on FreeBSD.
        unnamed = {**files, **_workflow({"bsd": _job(_setup("vmactions/freebsd-vm@v1", {"run": build.format("c++")}))})}
        with temp_project(unnamed) as root:
            self.assertIn("freebsd / clang (runner default)", " ".join(platform_matrix.run(make_context(root)).details))

    def test_a_differential_run_fails_only_on_new_findings(self) -> None:
        """Differential ShellCheck fails only on new findings: warnings as errors not enforced (#487, pi-hole)."""
        scripts = {"bin/run.sh": "#!/bin/sh\nset -eu\necho hi\n"}
        differential = _setup("redhat-plumbers-in-action/differential-shellcheck@v5", {"severity": "warning"})
        files = {**scripts, **_workflow({"lint": _job(differential)})}
        result = self._result(warnings_as_errors, files)
        self.assertEqual(result.status, Status.WARN, result)
        self.assertIn(
            "fails only on the findings a change adds (Differential ShellCheck)",
            " ".join(result.details),
        )
        self.assertEqual(self._result(compiler_warnings, files).status, Status.PASS)
        whole = {**scripts, **_workflow({"lint": _job(_setup("ludeeus/action-shellcheck@2.0.0", {}))})}
        self.assertEqual(self._result(warnings_as_errors, whole).status, Status.PASS)

    def test_actions_run_the_tools_they_wrap(self) -> None:
        """Wrapper actions run the tools they wrap (py-actions/flake8, setup-xvfb, racket-package-ci-action...)."""
        for name, (check, files, step) in WRAPPER_ACTIONS.items():
            with self.subTest(action=name):
                result = self._result(check, {**files, **_workflow({"lint": _job(step)})})
                self.assertEqual(result.status, Status.PASS, result)
