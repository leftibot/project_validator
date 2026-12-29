"""Expected failures for GitHub Actions and GitLab CI reading bugs (upstream #209 to #215).

Each test asserts the correct behaviour; when the bug is fixed it passes unexpectedly and its decorator goes.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Mapping
from types import MappingProxyType

from emptyproof.checks.action_pinning import action_pinning
from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.link_check import link_check
from emptyproof.checks.sanitizers import sanitizers
from emptyproof.checks.tests_run import tests_run
from emptyproof.ci.github_expressions import Known, rendered
from emptyproof.core import Status
from emptyproof.facts import CiJob, Command, Unknown
from emptyproof.questions.pinning import pinning
from tests.support import GITHUB_WORKFLOW, ci_jobs, make_context, run_check, temp_project

type Job = Mapping[str, object]

NOTHING: Mapping[str, object] = MappingProxyType({})
CALLED = ".github/workflows/w.yml"
CALLED_WORKFLOW = (
    "on: workflow_call\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: swift test\n"
)
COMPOSITE = "runs:\n  using: composite\n  steps:\n    - run: {}\n      shell: bash\n"
NODE_ACTION = "runs:\n  using: node24\n  main: index.js\n"
# The targets of same-repository references: a composite action and a reusable workflow.
LOCAL_TARGETS = {".github/actions/x/action.yml": COMPOSITE.format("echo hi"), CALLED: CALLED_WORKFLOW}
GIT_CONFIG = (
    '[remote "origin"]\n\turl = https://github.com/me/repo.git\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
)
UBUNTU = "ubuntu-latest"

# Caller matrix and `with:`, callee job, declared inputs, and the OSes the jobs run on.
INPUT_VARIANTS: tuple[tuple[str, Job, Job, Job, list[str]], ...] = (
    (  # googletest: `with: os:` per matrix entry; `container:` whose image is empty off linux
        "google/googletest",
        {"strategy": {"matrix": {"os": [UBUNTU, "macos-latest"]}}, "with": {"os": "${{ matrix.os }}"}},
        {"runs-on": "${{ inputs.os }}", "container": {"image": ""}, "steps": [{"run": "cmake -B b"}]},
        {},
        ["linux", "macos"],
    ),
    (  # poetry: a nested matrix object's field passed as an input
        "python-poetry/poetry",
        {"strategy": {"matrix": {"os": [{"image": "windows-latest"}]}}, "with": {"runner": "${{ matrix.os.image }}"}},
        {"runs-on": "${{ inputs.runner }}", "steps": []},
        {},
        ["windows"],
    ),
    (  # devenv: a JSON list of runner labels passed through fromJSON
        "cachix/devenv",
        {
            "strategy": {
                "matrix": {"include": [{"system": "x86_64-linux", "runs-on": '["self-hosted", "linux", "X64"]'}]}
            },
            "with": {"runs-on": "${{ matrix.runs-on }}"},
        },
        {"runs-on": "${{ fromJSON(inputs.runs-on) }}", "steps": []},
        {},
        ["linux"],
    ),
    (  # grafana/helm-charts: no `with:`, so the declared default applies
        "grafana/helm-charts",
        {},
        {"runs-on": "${{ inputs.runner }}", "steps": []},
        {"runner": {"type": "string", "default": "macos-latest"}},
        ["macos"],
    ),
)
# Homebrew's cask audit: an include-only matrix whose macOS entry has no container.
BREW_AUDIT: Job = {
    "runs-on": "${{ matrix.runs-on }}",
    "container": {"image": "${{ matrix.container }}"},
    "strategy": {
        "matrix": {"include": [{"runs-on": UBUNTU, "container": "ghcr.io/homebrew/brew:main"}, {"runs-on": "macos-26"}]}
    },
    "steps": [],
}

# bloc: a composite action run in each package of a computed matrix.
DART_PACKAGE_ACTION = (
    "inputs:\n  working_directory:\n    default: .\nruns:\n  using: composite\n  steps:\n"
    "    - run: dart test --coverage=coverage\n      shell: bash\n"
    "      working-directory: ${{ inputs.working_directory }}\n"
)
BLOC_JOB: Job = {
    "runs-on": UBUNTU,
    "strategy": {"matrix": {"package": "${{ fromJSON(needs.changes.outputs.packages) }}"}},
    "steps": [{"uses": "./.github/actions/pkg", "with": {"working_directory": "packages/${{ matrix.package }}"}}],
}
BLOC = {
    ".github/actions/pkg/action.yml": DART_PACKAGE_ACTION,
    "packages/a/pubspec.yaml": "name: a\n",
    "packages/a/lib/a.dart": "",
    "packages/a/test/a_test.dart": "import 'package:test/test.dart';\nvoid main() { test('x', () {}); }\n",
}

# An expression, its matrix combination, and what GitHub renders.
RENDERED: tuple[tuple[str, Mapping[str, object], str], ...] = (
    ("matrix.a || 'x'", {"a": 1.2}, "1.2"),  # mkdocs: hatch run +py=${{ matrix.py || matrix.python-version }}
    ("matrix.os || 'ubuntu-latest'", {"os": "windows-latest"}, "windows-latest"),  # flask's runs-on
    ("matrix.os || 'ubuntu-latest'", {}, UBUNTU),
    ("matrix.sanitizers && '-fsanitize=address,undefined' || ''", {"sanitizers": True}, "-fsanitize=address,undefined"),
    ("matrix.sanitizers && '-fsanitize=address,undefined' || ''", {}, ""),  # fmt's CXXFLAGS
    ("matrix.gen && '-G' || ''", {"gen": "Ninja"}, "-G"),  # fmt's cmake line
    ("(matrix.language == 'swift' && 'macos-latest') || 'ubuntu-latest'", {"language": "swift"}, "macos-latest"),
)
FLASK_TESTS: Job = {
    "runs-on": "${{ matrix.os || 'ubuntu-latest' }}",
    "strategy": {"matrix": {"include": [{"os": "windows-latest"}, {"python": "3.14"}]}},
    "steps": [],
}
FMT_LINUX: Job = {
    "runs-on": UBUNTU,
    "strategy": {"matrix": {"include": [{"cxx": "g++-14", "sanitizers": True}, {"cxx": "clang++-20"}]}},
    "steps": [
        {
            "env": {"CXXFLAGS": "${{ matrix.sanitizers && '-fsanitize=address,undefined' || '' }}"},
            "run": "cmake -B build\ncmake --build build",
        }
    ],
}
FMT = {"CMakeLists.txt": "cmake_minimum_required(VERSION 3.21)\nproject(p LANGUAGES CXX)\n", "src/a.cpp": ""}

SPHINX = {"docs/conf.py": 'project = "Shop"\nextensions = []\n', "docs/index.rst": "Shop\n====\n"}
LINKCHECK_ADVISORY: Job = {"runs-on": UBUNTU, "steps": [{"run": "make linkcheck", "continue-on-error": True}]}
CLANG_FORMAT = {
    ".clang-format": "BasedOnStyle: LLVM\n",
    "src/a.cpp": "",
    "CMakeLists.txt": "project(p LANGUAGES CXX)\n",
}
STYLE_ADVISORY: Job = {"script": ["clang-format --dry-run -Werror src/a.cpp"], "allow_failure": True}


def _workflow(**jobs: object) -> str:
    return json.dumps({"jobs": jobs})


def _calling(caller: Job, callee: Job, inputs: Job = NOTHING) -> dict[str, str]:
    """ci.yml's job `m` calls local w.yml with `caller`'s matrix and `with:`; w.yml declares `inputs`, job `callee`."""
    called = {"on": {"workflow_call": {"inputs": inputs}}, "jobs": {"build": callee}}
    return {GITHUB_WORKFLOW: _workflow(m={"uses": f"./{CALLED}", **caller}), CALLED: json.dumps(called)}


def _npm_test_in(directory: str, level: str) -> dict[str, str]:
    """A workflow running `npm test` with `defaults.run.working-directory` at `level`, and package.json there only."""
    job: dict[str, object] = {"runs-on": UBUNTU, "steps": [{"run": "npm test"}]}
    document: dict[str, object] = {"jobs": {"build": job}}
    (document if level == "workflow" else job)["defaults"] = {"run": {"working-directory": directory}}
    return {
        GITHUB_WORKFLOW: json.dumps(document),
        f"{directory}/package.json": json.dumps({"scripts": {"test": "node t.js"}}),
    }


def _facts(files: Mapping[str, str]) -> tuple[list[tuple[tuple[str, ...], str | None]], list[str], list[str]]:
    """The commands (argv, directory), unknown subjects and job OSes of `files`."""
    with temp_project(files) as root:
        facts = make_context(root).facts
    commands = [(command.argv, command.directory) for command in facts.of(Command)]
    return commands, [unknown.subject for unknown in facts.of(Unknown)], [job.os for job in facts.of(CiJob)]


def _oses(files: Mapping[str, str]) -> list[str]:
    return sorted(job.os for job in ci_jobs(files))


class SameRepositoryReferenceTests(unittest.TestCase):
    def test_references_with_the_dollar_prefix_have_nothing_to_pin(self) -> None:
        """`$/.github/...` references run at the triggering commit, like `./`, so need no pin (junit5, pytest, ...)."""
        action = _workflow(build={"runs-on": UBUNTU, "steps": [{"uses": "$/.github/actions/x"}]})
        workflow = _workflow(call={"uses": f"$/{CALLED}"})
        for uses, ci in (("$/.github/actions/x", action), (f"$/{CALLED}", workflow)):
            with self.subTest(uses=uses):
                self.assertIsNone(pinning(uses))
                result = run_check(action_pinning, {GITHUB_WORKFLOW: ci, **LOCAL_TARGETS})
                self.assertEqual(result.status, Status.PASS, result)

    def test_the_repositorys_own_action_is_read(self) -> None:
        """`uses: ./` runs the root action.yml; composite or JavaScript, it is not unknown (actions/checkout, ...)."""
        workflow = {GITHUB_WORKFLOW: _workflow(test={"runs-on": UBUNTU, "steps": [{"uses": "./"}]})}
        for action, commands in ((COMPOSITE.format("shellcheck x.sh"), {("shellcheck", "x.sh")}), (NODE_ACTION, set())):
            with self.subTest(using=action.splitlines()[1].strip()):
                found, unknowns, _ = _facts({**workflow, "action.yml": action})
                self.assertEqual(unknowns, [])
                self.assertLessEqual(commands, {argv for argv, _ in found})

    def test_a_same_repository_workflow_referenced_by_its_full_name_is_read(self) -> None:
        """A reusable workflow of this repository by its full name is read like `./` (swift-nio, ruff, dune)."""
        caller = _workflow(ci={"uses": f"me/repo/{CALLED}@main"})
        commands, unknowns, oses = _facts({GITHUB_WORKFLOW: caller, CALLED: CALLED_WORKFLOW, ".git/config": GIT_CONFIG})
        self.assertEqual(unknowns, [])
        self.assertEqual(oses, ["linux"])
        self.assertIn(("swift", "test"), [argv for argv, _ in commands])


class CalledWorkflowInputTests(unittest.TestCase):
    def test_inputs_come_from_the_caller_and_an_empty_container_is_none(self) -> None:
        """`inputs.*` take the caller's `with:` per combination, or defaults; an empty `container:` image is not linux
        (googletest, poetry, Homebrew, ...)."""
        for project, caller, callee, inputs, expected in INPUT_VARIANTS:
            with self.subTest(project=project):
                self.assertEqual(_oses(_calling(caller, callee, inputs)), expected)
        with self.subTest(project="Homebrew/brew"):
            self.assertEqual(_oses({GITHUB_WORKFLOW: _workflow(audit=BREW_AUDIT)}), ["linux", "macos"])


class WorkingDirectoryTests(unittest.TestCase):
    def test_the_default_working_directory_and_a_composite_actions_directory_input_apply(self) -> None:
        """`defaults.run.working-directory` locates package.json (devenv); a composite action over a computed matrix
        leaves no package definitely untested (bloc)."""
        for level in ("workflow", "job"):
            with self.subTest(level=level):
                commands, unknowns, _ = _facts(_npm_test_in("sub", level))
                self.assertEqual(unknowns, [])
                self.assertIn((("node", "t.js"), "sub"), commands)
        with self.subTest(project="felangel/bloc"):
            result = run_check(tests_run, {GITHUB_WORKFLOW: _workflow(test=BLOC_JOB), **BLOC})
            self.assertNotIn(result.status, (Status.WARN, Status.FAIL), result)


class CompositeInputTests(unittest.TestCase):
    def test_an_input_the_caller_leaves_out_is_empty(self) -> None:
        """A composite action's `inputs.<name>` is the caller's value, else the default, else empty (upstream #302)."""
        action = (
            "inputs:\n  flags:\n    required: false\nruns:\n  using: composite\n  steps:\n"
            "    - run: ctest ${{ inputs.flags }} --test-dir build\n      shell: bash\n"
        )
        job: Job = {"runs-on": UBUNTU, "steps": [{"uses": "./.github/actions/t"}]}
        given: Job = {"runs-on": UBUNTU, "steps": [{"uses": "./.github/actions/t", "with": {"flags": "-V"}}]}
        for steps, expected in (
            (job, ("ctest", "--test-dir", "build")),
            (given, ("ctest", "-V", "--test-dir", "build")),
        ):
            with self.subTest(expected=expected):
                files = {".github/actions/t/action.yml": action, GITHUB_WORKFLOW: _workflow(test=steps)}
                commands, _, _ = _facts(files)
                self.assertIn(expected, [argv for argv, _ in commands])


class ExpressionOperandTests(unittest.TestCase):
    def test_and_and_or_yield_the_deciding_operand(self) -> None:
        """GitHub's `&&` and `||` yield the deciding operand, as in JavaScript (fmt, flask, ...)."""
        for expression, matrix, expected in RENDERED:
            with self.subTest(expression=expression, matrix=dict(matrix)):
                self.assertEqual(rendered(expression, Known(os="linux", matrix=matrix, env={})), expected)
        with self.subTest(project="pallets/flask"):
            self.assertEqual(_oses({GITHUB_WORKFLOW: _workflow(tests=FLASK_TESTS)}), ["linux", "windows"])
        with self.subTest(project="fmtlib/fmt"):
            result = run_check(sanitizers, {GITHUB_WORKFLOW: _workflow(linux=FMT_LINUX), **FMT})
            self.assertEqual(result.status, Status.PASS, result)


class AdvisoryStepTests(unittest.TestCase):
    def test_a_step_that_cannot_fail_the_pipeline_is_no_gate(self) -> None:
        """`continue-on-error: true` or GitLab's `allow_failure: true` never fails the pipeline, so gates nothing
        (python/devguide, GNOME/glib)."""
        with self.subTest(provider="GitHub Actions"):
            makefile = {"Makefile": "linkcheck:\n\tsphinx-build -b linkcheck docs docs/_build/linkcheck\n"}
            result = run_check(link_check, {**SPHINX, **makefile, GITHUB_WORKFLOW: _workflow(docs=LINKCHECK_ADVISORY)})
            self.assertEqual(result.status, Status.FAIL, result)
        with self.subTest(provider="GitLab CI"):
            result = run_check(
                code_formatting, {**CLANG_FORMAT, ".gitlab-ci.yml": json.dumps({"style": STYLE_ADVISORY})}
            )
            self.assertNotEqual(result.status, Status.PASS, result)
