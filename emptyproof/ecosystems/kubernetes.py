"""Kubernetes: Helm charts, kustomizations and manifests (YAML with `apiVersion`, `kind` and `metadata` in a
manifests directory), recognised by content.

Asked: linting (`helm lint`, chart-testing, kube-linter), policy scanning (kube-linter, checkov, polaris, ...), tests
(helm-unittest, or chart test hooks via `helm test` / `ct install`) and schema validation (kubeconform, kubeval,
`helm lint --strict`). Not yet: Kubernetes versions as a platform axis, and `Chart.lock` as a dependency rule (#24).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath

from emptyproof import yaml_support
from emptyproof.core import Context, Project
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.arguments import option_values, starts_with
from emptyproof.facts.expansion import Action, CommandExpander, Expansion, Script, found_at, joined
from emptyproof.facts.schema import validated, validator
from emptyproof.facts.security import scanned, scanner
from emptyproof.facts.settings import file_reader
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import all_of, combined, defined_by, starts, when, with_option
from emptyproof.tools.misconfiguration import misconfiguration_scanner, misconfiguration_scanners

KUBERNETES = "Kubernetes"
KUBERNETES_ONLY = frozenset({KUBERNETES})
# What the manifests, and the tests, are written in.
YAML = frozenset({"YAML"})


# --- Recognition ----------------------------------------------------------------------------------------------------

_CHART_FILES = frozenset({"Chart.yaml", "Chart.yml"})
_KUSTOMIZATION_FILES = frozenset({"kustomization.yaml", "kustomization.yml", "Kustomization"})
# A manifest has these top-level keys and sits in a manifests directory; elsewhere the keys may be another tool's
# (a Backstage catalog, a kind cluster configuration).
_MANIFEST_DIRECTORIES = frozenset(
    {
        "k8s",
        "kubernetes",
        "kube",
        "manifests",
        "manifest",
        "deploy",
        "deployment",
        "deployments",
        "kustomize",
        "overlays",
        "base",
        "charts",
        "chart",
        "helm",
        "templates",
    }
)
_MANIFEST_KEYS = tuple(re.compile(rf"^{key}:", re.MULTILINE) for key in ("apiVersion", "kind", "metadata"))


def _is_manifest(project: Project, path: str) -> bool:
    parts = [part.lower() for part in PurePosixPath(path).parts[:-1]]
    if not any(part in _MANIFEST_DIRECTORIES for part in parts):
        return False
    head = project.read_head(path)
    return all(key.search(head) for key in _MANIFEST_KEYS)


def kubernetes_project(project: Project) -> frozenset[str]:
    """Whether the project has a Helm chart, a kustomization, or manifests in a manifests directory."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _CHART_FILES or name in _KUSTOMIZATION_FILES:
            return KUBERNETES_ONLY
        if name.endswith((".yaml", ".yml")) and _is_manifest(project, path):
            return KUBERNETES_ONLY
    return frozenset()


KUBERNETES_ECOSYSTEM = Ecosystem(
    label="Kubernetes",
    links={"Kubernetes": "https://kubernetes.io/"},
    kind="format",
    languages=KUBERNETES_ONLY,
    # A chart's named templates (`_helpers.tpl`) are not a format of their own.
    ambiguous_suffixes={".tpl": None},
    detect=kubernetes_project,
    ci_programs=(
        ("helm",),
        ("kubectl",),
        ("kustomize",),
        ("ct",),
        ("kube-linter",),
        ("kubeconform",),
        ("kubeval",),
        ("kind",),
        ("k3d",),
        ("minikube",),
        ("polaris",),
        ("kyverno",),
        ("kube-score",),
    ),
    ci_usage=re.compile(
        r"(?<![\w-])(?:kind-action|k3d-action|chart-testing-action|setup-helm|setup-kubectl|k8s-deploy"
        r"|kube-linter-action)\b"
    ),
)


# --- Tests ----------------------------------------------------------------------------------------------------------

HELM_UNITTEST_TESTS = TestFiles(
    name="helm-unittest tests (tests/*_test.yaml or unittests/)",
    languages=KUBERNETES_ONLY,
    path=re.compile(r"(?:^|/)(?:unit)?tests/.+_test\.ya?ml$"),
    contains=re.compile(r"^suite:", re.MULTILINE),
    written_in=YAML,
)
HELM_TEST_HOOKS = TestFiles(
    name="Helm test hooks (templates/tests/*.yaml)",
    languages=KUBERNETES_ONLY,
    path=re.compile(r"(?:^|/)templates/tests/.+\.ya?ml$"),
    contains=re.compile(r"helm\.sh/hook['\"]?:\s*['\"]?test"),
    written_in=YAML,
)
HELM_UNITTEST = test_runner(
    name="helm-unittest",
    languages=KUBERNETES_ONLY,
    how="helm unittest <chart>",
    runs=when(starts(("helm", "unittest")), tested),
    tests=tests_of(HELM_UNITTEST_TESTS.name),
)
# chart-testing runs its configuration's `additional-commands` on each chart it lints. `{{ .Path }}` (the chart) is
# kept as a variable, so `{{ .Path }}/ci/lint.sh` is not read as a top-level file.
CT_CONFIGURATION = ("ct.yaml", "ct.yml", ".github/ct.yaml", ".github/ct.yml")


def _ct_commands(command: Command, context: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if not starts_with(argv, ("ct", "lint"), ("ct", "lint-and-install")):
        return None
    named = option_values(argv, "--config")
    path = joined(command.directory, named[0]) if named else found_at(context, command.directory, CT_CONFIGURATION)
    if path is None or not context.project.exists(path):
        return None
    try:
        configuration = yaml_support.load(context.project.read_text(path))
    except yaml_support.YamlError:
        return [
            Unknown(
                origin=Origin(path=path),
                subject=f"the chart-testing configuration {path}",
                reason="it does not parse",
                hides="commands",
            )
        ]
    commands = configuration.get("additional-commands") if isinstance(configuration, Mapping) else None
    texts = (str(text).replace("{{ .Path }}", "$CT_CHART") for text in commands) if isinstance(commands, list) else ()
    return [Script(text=text, origin=Origin(path=path, at=("additional-commands",))) for text in texts] or None


CT_COMMANDS = CommandExpander(name="chart-testing additional commands", expand=_ct_commands)
# chart-testing's `ct install` installs each changed chart and runs its tests.
HELM_TEST = test_runner(
    name="helm test",
    languages=KUBERNETES_ONLY,
    how="helm test <release> (or ct install, which installs the chart and runs its test hooks)",
    runs=when(starts(("helm", "test"), ("ct", "install"), ("ct", "lint-and-install")), tested),
    tests=tests_of(HELM_TEST_HOOKS.name),
)


# --- Schema validation ----------------------------------------------------------------------------------------------

KUBECONFORM = validator(
    name="kubeconform",
    languages=KUBERNETES_ONLY,
    how="kubeconform -strict <manifests> (helm template <chart> | kubeconform -strict)",
    validates=when(starts(("kubeconform",)), validated),
)
KUBEVAL = validator(
    name="kubeval",
    languages=KUBERNETES_ONLY,
    how="kubeval <manifests>",
    validates=when(starts(("kubeval",)), validated),
)
# Validates the chart's values against values.schema.json and fails on warnings.
HELM_LINT_STRICT = validator(
    name="helm lint --strict",
    languages=KUBERNETES_ONLY,
    how="helm lint --strict <chart>",
    validates=when(all_of(starts(("helm", "lint")), with_option("--strict")), validated),
)


# --- Lints and policy scanners --------------------------------------------------------------------------------------

HELM_LINT = analyzer(
    name="helm lint",
    languages=KUBERNETES_ONLY,
    how="helm lint <chart>",
    analyses=when(starts(("helm", "lint")), analysed),
)
CHART_TESTING = analyzer(
    name="chart-testing",
    languages=KUBERNETES_ONLY,
    how="ct lint",
    analyses=when(starts(("ct", "lint"), ("ct", "lint-and-install")), analysed),
)
KUBE_LINTER_SETTINGS = file_reader("kube-linter", (".kube-linter.yaml", ".kube-linter.yml"))
_KUBE_LINTER_RUNS = starts(("kube-linter", "lint"))
# kube-linter's checks are security and reliability policies (non-root user, resource limits), so it also scans.
KUBE_LINTER = combined(
    analyzer(
        name="kube-linter",
        languages=KUBERNETES_ONLY,
        how="kube-linter lint <manifests> (or stackrox/kube-linter-action)",
        analyses=when(_KUBE_LINTER_RUNS, analysed),
        rules=defined_by(files=(KUBE_LINTER_SETTINGS.name,)),
    ),
    scanner(
        name="kube-linter",
        languages=KUBERNETES_ONLY,
        how="kube-linter lint <manifests>",
        scans=when(_KUBE_LINTER_RUNS, scanned),
    ),
)
POLARIS = misconfiguration_scanner(
    "polaris", KUBERNETES_ONLY, "polaris audit --audit-path <manifests>", starts(("polaris", "audit"))
)
KYVERNO = misconfiguration_scanner(
    "kyverno",
    KUBERNETES_ONLY,
    "kyverno apply <policies> --resource <manifests>",
    starts(("kyverno", "apply"), ("kyverno", "test")),
)
KUBE_SCORE = misconfiguration_scanner(
    "kube-score", KUBERNETES_ONLY, "kube-score score <manifests>", starts(("kube-score", "score"))
)
MISCONFIGURATION_SCANNERS = misconfiguration_scanners(KUBERNETES_ONLY)


def _kube_linter_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    configuration = ("--config", inputs["config"]) if inputs.get("config") else ()
    return (("kube-linter", "lint", *configuration, inputs.get("directory", ".")),)


KUBE_LINTER_ACTION = Action(name="stackrox/kube-linter-action", runs=_kube_linter_action)
