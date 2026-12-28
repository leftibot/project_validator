"""Multi-ecosystem dependency auditors: osv-scanner, trivy, snyk, GitLab Dependency Scanning, GitHub dependency review.

Each auditor covers only the languages whose lockfiles it reads (`multi_ecosystem_audits`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace

from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.expansion import Action
from project_validator.facts.shell import split_words
from project_validator.facts.tools import Run, Tool, starts, when

_TRIVY_FILESYSTEM = frozenset({"fs", "filesystem", "repo", "repository"})


def _trivy(command: Command, _facts: Facts) -> Run | None:
    """trivy scanning the checkout (`trivy fs .`), not an image."""
    argv = resolved(command)
    return audited() if starts_with(argv, *(("trivy", scans) for scans in _TRIVY_FILESYSTEM)) else None


def _gitlab_dependency_scanning(command: Command, _facts: Facts) -> Run | None:
    argv = resolved(command)
    template = argv[:1] == ("gitlab-template",) and any("Dependency-Scanning" in word for word in argv)
    return audited() if template else None


# The languages whose lockfiles each auditor reads. All read the common ones; pubspec.lock (Dart) only osv-scanner,
# trivy and GitHub's dependency graph; mix.lock (Elixir) osv-scanner, trivy and snyk; conan.lock (C and C++, #734)
# osv-scanner and trivy; sbt (Scala) snyk, GitLab and GitHub; nothing reads rebar.lock.
_LOCKFILE_LANGUAGES = frozenset(
    {"JavaScript", "TypeScript", "Python", "Go", "Rust", "Java", "Kotlin", "C#", "F#", "PHP", "Ruby", "Swift"}
)
OSV_SCANNER_LANGUAGES = _LOCKFILE_LANGUAGES | {"Dart", "Elixir", "C", "C++"}
TRIVY_LANGUAGES = _LOCKFILE_LANGUAGES | {"Dart", "Elixir", "C", "C++"}
SNYK_LANGUAGES = _LOCKFILE_LANGUAGES | {"Scala", "Elixir"}
GITLAB_DEPENDENCY_SCANNING_LANGUAGES = _LOCKFILE_LANGUAGES | {"Scala"}
DEPENDENCY_GRAPH_LANGUAGES = _LOCKFILE_LANGUAGES | {"Dart", "Scala"}


# actions/dependency-review-action fails a pull request that adds a vulnerable dependency (upstream #486); with
# `warn-only` it only reports. It runs as this command.
DEPENDENCY_REVIEW = "dependency-review-action"


def _dependency_review(command: Command, _facts: Facts) -> Run | None:
    argv = resolved(command)
    if argv[:1] != (DEPENDENCY_REVIEW,):
        return None
    return replace(audited(), advisory="it only warns with warn-only" if "--warn-only" in argv else "")


def _github(read: frozenset[str]) -> Tool:
    return auditor(
        name="dependency review",
        languages=read,
        how="actions/dependency-review-action",
        audits=_dependency_review,
    )


def _gitlab(read: frozenset[str]) -> Tool:
    return auditor(
        name="GitLab Dependency Scanning",
        languages=read,
        how="GitLab Dependency Scanning (Security/Dependency-Scanning.gitlab-ci.yml)",
        audits=_gitlab_dependency_scanning,
    )


def _osv_scanner(read: frozenset[str]) -> Tool:
    return auditor(
        name="osv-scanner", languages=read, how="osv-scanner", audits=when(starts(("osv-scanner",)), audited)
    )


def _trivy_fs(read: frozenset[str]) -> Tool:
    return auditor(name="trivy", languages=read, how="trivy fs", audits=_trivy)


def _snyk(read: frozenset[str]) -> Tool:
    return auditor(name="snyk", languages=read, how="snyk test", audits=when(starts(("snyk", "test")), audited))


_AUDITORS: tuple[tuple[frozenset[str], Callable[[frozenset[str]], Tool]], ...] = (
    (GITLAB_DEPENDENCY_SCANNING_LANGUAGES, _gitlab),
    (OSV_SCANNER_LANGUAGES, _osv_scanner),
    (TRIVY_LANGUAGES, _trivy_fs),
    (SNYK_LANGUAGES, _snyk),
    (DEPENDENCY_GRAPH_LANGUAGES, _github),
)


def multi_ecosystem_audits(languages: frozenset[str]) -> tuple[Tool, ...]:
    """The auditors that read lockfiles of `languages`, each limited to those languages."""
    return tuple(make(read) for reads, make in _AUDITORS if (read := languages & reads))


OSV_SCANNER_ACTION = Action(
    name="google/osv-scanner-action/osv-scanner-action",
    runs=lambda inputs: (("osv-scanner", *split_words(inputs.get("scan-args", "-r ./"))),),
)
_TRIVY_SCAN_TYPES = {
    "image": ("image",),
    "config": ("config",),
    "fs": ("fs",),
    "filesystem": ("fs",),
    "repo": ("repo",),
    "repository": ("repo",),
    "rootfs": ("rootfs",),
    "sbom": ("sbom",),
}


def _trivy_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`aquasecurity/trivy-action` as `trivy <scan-type> [--scanners …] [--exit-code …] <ref>`; the default scan type
    is image."""
    words = _TRIVY_SCAN_TYPES.get(inputs.get("scan-type", "image"))
    if words is None:
        return ()
    scanners = ("--scanners", inputs["scanners"]) if inputs.get("scanners") else ()
    exit_code = ("--exit-code", inputs["exit-code"]) if inputs.get("exit-code") else ()
    reference = inputs.get("image-ref", ".") if words == ("image",) else inputs.get("scan-ref", ".")
    return (("trivy", *words, *scanners, *exit_code, reference),)


TRIVY_ACTION = Action(name="aquasecurity/trivy-action", runs=_trivy_action)
SNYK_ACTIONS = tuple(
    Action(name=f"snyk/actions/{flavour}", runs=lambda inputs: (("snyk", *split_words(inputs.get("command", "test"))),))
    for flavour in ("node", "python", "golang", "gradle", "maven", "php", "ruby", "dotnet", "swift", "cocoapods")
)
DEPENDENCY_REVIEW_ACTION = Action(
    name="actions/dependency-review-action",
    runs=lambda inputs: ((DEPENDENCY_REVIEW, *(("--warn-only",) if inputs.get("warn-only") == "true" else ())),),
)
