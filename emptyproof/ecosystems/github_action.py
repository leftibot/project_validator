"""GitHub Action repositories: the product is a reusable action (`action.yml` at the root).

Asks that a workflow uses the action (`uses: ./`) as its self-test, actionlint lints the workflows, and zizmor audits
them and the action. The action's YAML and code are judged by their own profiles.

Left to other checks: strict pinning (`action-pinning`), `action.yml` metadata (`packaging`, #30), and multi-OS
self-tests (upstream #227).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from emptyproof.core import Project
from emptyproof.ecosystems.model import ACTION_FILES, Ecosystem
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.expansion import Action
from emptyproof.facts.manifests import read_json
from emptyproof.facts.security import scanned, scanner
from emptyproof.facts.settings import file_reader
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import defined_by, starts, when

GITHUB_ACTION = "GitHub Action"
GITHUB_ACTION_ONLY = frozenset({GITHUB_ACTION})
YAML = frozenset({"YAML"})


# Root manifests of another package or workspace: the repository's product is that package, the action a side
# feature. A JavaScript action's package.json and a Docker action's go.mod are the action's own.
_OTHER_PACKAGES = re.compile(
    r"pyproject\.toml|setup\.py|Cargo\.toml|composer\.json|pom\.xml|build\.gradle(?:\.kts)?|CMakeLists\.txt|meson\.build"
    r"|Package\.swift|mix\.exs|.+\.(?:rockspec|gemspec|cabal|csproj|nimble)|pnpm-workspace\.yaml|lerna\.json"
)


def _beside_a_package(project: Project) -> bool:
    """Whether the root holds another package's manifest, or a package.json with workspaces (not one that does not
    parse: `PACKAGE_JSON_DEPENDENCIES` reports it unknown)."""
    if any(_OTHER_PACKAGES.fullmatch(path) for path in project.files() if "/" not in path):
        return True
    if not project.exists("package.json"):
        return False
    manifest = read_json(project.read_text("package.json"))
    return isinstance(manifest, dict) and "workspaces" in manifest


def action_repository(project: Project) -> frozenset[str]:
    """Whether the product is an action: defined at the root, with no other package beside it (upstream #183)."""
    defined = any(project.exists(name) for name in ACTION_FILES)
    return GITHUB_ACTION_ONLY if defined and not _beside_a_package(project) else frozenset()


GITHUB_ACTION_ECOSYSTEM = Ecosystem(
    label="GitHub Action",
    links={
        "GitHub Action": "https://docs.github.com/en/actions/sharing-automations/creating-actions/about-custom-actions",
    },
    kind="format",
    languages=GITHUB_ACTION_ONLY,
    detect=action_repository,
    # No ci_programs: actionlint and zizmor run in every repository (`ci-lint`), so they show nothing.
)


# --- The self-test: a workflow of the repository uses the action -----------------------------------------------------

# `uses: ./` runs the action from the checkout; a deeper path (`./.github/actions/x`) is a local action.
_USES_ITSELF = re.compile(r"^\s*-?\s*uses:\s*['\"]?\./['\"]?\s*(?:#.*)?$", re.MULTILINE)
# The pseudo-command `uses: ./` expands to, so the test runner can claim it.
USES_ITSELF = "uses-the-action-itself"

SELF_TESTS = TestFiles(
    name="workflows that use the action itself (uses: ./)",
    languages=GITHUB_ACTION_ONLY,
    path=re.compile(r"^\.github/workflows/.+\.ya?ml$"),
    contains=_USES_ITSELF,
    written_in=YAML,
)
SELF_TEST = test_runner(
    name="the action's own workflow",
    languages=GITHUB_ACTION_ONLY,
    how="a workflow step `uses: ./`, which runs the action from the checkout",
    runs=when(starts((USES_ITSELF,)), tested),
    tests=tests_of(SELF_TESTS.name),
)
USES_ITSELF_ACTION = Action(name="./", runs=lambda _inputs: ((USES_ITSELF,),))


# --- Linting and auditing the workflows and the action ---------------------------------------------------------------

ACTIONLINT_SETTINGS = file_reader("actionlint", (".github/actionlint.yaml", ".github/actionlint.yml"))
ACTIONLINT = analyzer(
    name="actionlint",
    languages=GITHUB_ACTION_ONLY,
    how="actionlint (or rhysd/actionlint)",
    analyses=when(starts(("actionlint",)), analysed),
    rules=defined_by(files=(ACTIONLINT_SETTINGS.name,)),
)
ACTIONLINT_ACTION = Action(name="rhysd/actionlint", runs=lambda _inputs: (("actionlint",),))
ZIZMOR_SETTINGS = file_reader("zizmor", ("zizmor.yml", ".github/zizmor.yml"))
# zizmor audits workflows and the action for template injection, unpinned uses and the like.
ZIZMOR = scanner(
    name="zizmor",
    languages=GITHUB_ACTION_ONLY,
    how="zizmor . (or zizmorcore/zizmor-action)",
    scans=when(starts(("zizmor",)), scanned),
    reads=(ZIZMOR_SETTINGS.name,),
)


def _zizmor_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    return (("zizmor", *inputs.get("inputs", ".").split()),)


ZIZMOR_ACTION = Action(name="zizmorcore/zizmor-action", runs=_zizmor_action)
WOODRUFFW_ZIZMOR_ACTION = Action(name="woodruffw/zizmor-action", runs=_zizmor_action)
