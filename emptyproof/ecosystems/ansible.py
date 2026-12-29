"""Ansible playbooks, roles and collections, a format recognised by content.

Asks that ansible-lint lints it (also for security, beside checkov and KICS) and that its molecule or ansible-test
tests run. Not yet judged: ansible-lint `--strict` as warnings-as-errors, and target platforms as a platform axis.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from emptyproof.core import Context, Project
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.ecosystems.python import PYTHON_ONLY, PYTHON_TEST_FILES
from emptyproof.facts import Command, Fact, Facts, Origin, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.arguments import option_values, program
from emptyproof.facts.expansion import Action, CommandExpander, Expansion, Invocation, found_at
from emptyproof.facts.manifests import Unreadable, read_toml, table_at
from emptyproof.facts.security import scanned, scanner
from emptyproof.facts.settings import SettingsReader, file_reader, yaml_settings
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, combined, defined_by, starts, when
from emptyproof.tools.misconfiguration import misconfiguration_scanner

ANSIBLE = "Ansible"
ANSIBLE_ONLY = frozenset({ANSIBLE})
# The language of playbooks, roles and tests.
YAML = frozenset({"YAML"})


# --- Recognition ----------------------------------------------------------------------------------------------------

_PROJECT_FILES = frozenset({"galaxy.yml", "galaxy.yaml", "ansible.cfg"})
_ROLE_META = re.compile(r"(?:^|/)meta/main\.ya?ml$")
_MOLECULE_SCENARIO = re.compile(r"(?:^|/)molecule/[^/]+/molecule\.ya?ml$")
# A play: a top-level list item naming its hosts, with tasks or roles to run on them.
_PLAY = re.compile(r"^-\s+(?:name|hosts):", re.MULTILINE)
_PLAY_HOSTS = re.compile(r"^(?:-\s+|\s+)hosts:", re.MULTILINE)
_PLAY_RUNS = re.compile(r"^\s+(?:tasks|roles|pre_tasks|post_tasks|handlers):", re.MULTILINE)


def _is_playbook(head: str) -> bool:
    return all(pattern.search(head) for pattern in (_PLAY, _PLAY_HOSTS, _PLAY_RUNS))


def ansible_project(project: Project) -> frozenset[str]:
    """Whether the project is Ansible's: a collection, a role, an `ansible.cfg`, a molecule scenario or a playbook."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _PROJECT_FILES or _MOLECULE_SCENARIO.search(path):
            return ANSIBLE_ONLY
        if _ROLE_META.search(path) and "galaxy_info" in project.read_head(path):
            return ANSIBLE_ONLY
        if name.endswith((".yml", ".yaml")) and _is_playbook(project.read_head(path)):
            return ANSIBLE_ONLY
    return frozenset()


ANSIBLE_ECOSYSTEM = Ecosystem(
    label="Ansible",
    links={"Ansible": "https://docs.ansible.com/"},
    kind="format",
    languages=ANSIBLE_ONLY,
    # Jinja templates (`.j2`) belong to Ansible but are not a format.
    ambiguous_suffixes={".j2": None},
    detect=ansible_project,
    ci_programs=(
        ("ansible",),
        ("ansible-playbook",),
        ("ansible-galaxy",),
        ("ansible-lint",),
        ("ansible-test",),
        ("molecule",),
    ),
    ci_usage=re.compile(r"(?<![\w-])ansible-lint(?:-action)?\b"),
)


# --- Tests ----------------------------------------------------------------------------------------------------------

MOLECULE_SCENARIOS = TestFiles(
    name="molecule scenarios (molecule/*/molecule.yml)",
    languages=ANSIBLE_ONLY,
    path=_MOLECULE_SCENARIO,
    written_in=YAML,
)
ANSIBLE_TEST_TARGETS = TestFiles(
    name="ansible-test integration targets (tests/integration/targets/*/tasks/main.yml)",
    languages=ANSIBLE_ONLY,
    path=re.compile(r"(?:^|/)tests/integration/targets/[^/]+/tasks/main\.ya?ml$"),
    written_in=YAML,
)
MOLECULE = test_runner(
    name="molecule",
    languages=ANSIBLE_ONLY,
    how="molecule test",
    runs=when(starts(("molecule", "test")), tested),
    tests=tests_of(MOLECULE_SCENARIOS.name),
)


def _read_scenario(path: str, text: str) -> Iterator[Fact]:
    if _MOLECULE_SCENARIO.search(path):
        yield from yaml_settings("molecule", path, text, "verifier")


MOLECULE_SETTINGS = SettingsReader(name="molecule", files=("molecule.yml", "molecule.yaml"), read=_read_scenario)


def _testinfra(command: Command, facts: Facts) -> Run | None:
    """`molecule test` with the testinfra verifier, which runs the scenario's pytest tests."""
    if not starts(("molecule", "test"))(command):
        return None
    read = [setting for setting in facts.settings("molecule") if setting.key == "name" and setting.value == "testinfra"]
    return tested(read=read) if read else None


# Python tests run by molecule's testinfra verifier.
TESTINFRA = test_runner(
    name="molecule's testinfra verifier",
    languages=PYTHON_ONLY,
    # Never suggested: a Python project is not told to adopt molecule.
    how="",
    runs=_testinfra,
    tests=tests_of(PYTHON_TEST_FILES.name),
    reads=("molecule",),
)
ANSIBLE_TEST = test_runner(
    name="ansible-test",
    languages=ANSIBLE_ONLY,
    how="ansible-test integration (in a collection)",
    runs=when(starts(("ansible-test", "integration"), ("ansible-test", "units")), tested),
    tests=tests_of(ANSIBLE_TEST_TARGETS.name),
)


# --- Lints and policy scanners --------------------------------------------------------------------------------------

ANSIBLE_LINT_SETTINGS = file_reader(
    "ansible-lint",
    (
        ".ansible-lint",
        ".ansible-lint.yml",
        ".ansible-lint.yaml",
        ".config/ansible-lint.yml",
        ".config/ansible-lint.yaml",
    ),
)
_ANSIBLE_LINT_RUNS = starts(("ansible-lint",))
# ansible-lint's rules include security ones (risky-*, no-log), so it is also a scanner.
ANSIBLE_LINT = combined(
    analyzer(
        name="ansible-lint",
        languages=ANSIBLE_ONLY,
        how="ansible-lint (or ansible/ansible-lint)",
        analyses=when(_ANSIBLE_LINT_RUNS, analysed),
        rules=defined_by(files=(ANSIBLE_LINT_SETTINGS.name,)),
    ),
    scanner(
        name="ansible-lint",
        languages=ANSIBLE_ONLY,
        how="ansible-lint (its risky-* and no-log rules)",
        scans=when(_ANSIBLE_LINT_RUNS, scanned),
    ),
)
ANSIBLE_LINT_ACTION = Action(name="ansible/ansible-lint", runs=lambda _inputs: (("ansible-lint",),))
ANSIBLE_LINT_COMMUNITY_ACTION = Action(
    name="ansible-community/ansible-lint-action", runs=lambda _inputs: (("ansible-lint",),)
)
# checkov and KICS read Ansible; trivy does not.
CHECKOV = misconfiguration_scanner("checkov", ANSIBLE_ONLY, "checkov -d . --framework ansible", starts(("checkov",)))
KICS = misconfiguration_scanner("KICS", ANSIBLE_ONLY, "kics scan -p .", starts(("kics", "scan")))


# --- antsibull-nox (#261) -------------------------------------------------------------------------------------------

# antsibull-nox: `nox` runs the sessions `antsibull-nox.toml` configures, also via its reusable workflow.
ANTSIBULL_NOX_WORKFLOW = Action(
    name="ansible-community/antsibull-nox/.github/workflows/reusable-nox-matrix.yml", runs=lambda _inputs: (("nox",),)
)
_ANTSIBULL_NOX = ("antsibull-nox.toml",)
# A session and what it runs.
_SESSIONS = {
    "ansible_test_sanity": ("ansible-test", "sanity"),
    "ansible_test_units": ("ansible-test", "units"),
    "ansible_test_integration": ("ansible-test", "integration"),
    "ansible_lint": ("ansible-lint",),
}
# The lint session's switches (`run_ruff_check = true`) and what each runs.
_LINTS = {
    "run_ruff_check": ("ruff", "check", "."),
    "run_ruff_format": ("ruff", "format", "--check", "."),
    "run_black": ("black", "--check", "."),
    "run_isort": ("isort", "--check", "."),
    "run_flake8": ("flake8",),
    "run_pylint": ("pylint",),
    "run_yamllint": ("yamllint", "."),
    "run_mypy": ("mypy",),
}


def _lint_commands(path: str, lint: Mapping[str, object]) -> Iterator[Invocation]:
    for switch, argv in _LINTS.items():
        if lint.get(switch) is True:
            configured = lint.get("mypy_config") if switch == "run_mypy" else None
            words = (*argv, "--config-file", configured) if isinstance(configured, str) else argv
            line = f"antsibull-nox's lint session ({switch})"
            yield Invocation(argv=words, line=line, origin=Origin(path=path, at=("sessions", "lint", switch)))


def _antsibull_nox_sessions(command: Command, context: Context) -> list[Expansion] | None:
    """The commands of the `antsibull-nox.toml` sessions `nox` runs: those named by `-e`/`-s`, or all."""
    argv = resolved(command)
    if program(argv) != "nox" or (path := found_at(context, command.directory, _ANTSIBULL_NOX)) is None:
        return None
    document = read_toml(context.project.read_text(path))
    if isinstance(document, Unreadable):
        return [document.unknown(path, f"the antsibull-nox configuration {path}")]
    sessions = table_at(document, "sessions")
    named = {name.replace("-", "_") for name in option_values(argv, "-e", "-s", "--session", "--sessions")}
    chosen = {name: value for name, value in sessions.items() if not named or any(name in found for found in named)}
    found: list[Expansion] = [
        Invocation(
            argv=_SESSIONS[name],
            line=f"antsibull-nox's {name} session",
            origin=Origin(path=path, at=("sessions", name)),
        )
        for name in chosen
        if name in _SESSIONS
    ]
    if isinstance(lint := chosen.get("lint"), Mapping):
        found.extend(_lint_commands(path, lint))
    return found or None


ANTSIBULL_NOX = CommandExpander(name="antsibull-nox sessions", expand=_antsibull_nox_sessions)
