"""Automated dependency updates: what update bots (Dependabot, Renovate) are configured to update, and the versioned
references a project reuses that they can update (a CircleCI orb, a pre-commit hook's `rev:`, a base image).

Which updater covers which reference is policy (policy/dependency_updates.toml).
"""

from __future__ import annotations

from dataclasses import dataclass

from project_validator.facts import Fact

# Reference kinds, as the policy table names them.
GITHUB_ACTIONS = "GitHub Actions"
CIRCLECI_ORBS = "CircleCI orbs"
GITLAB_PROJECT_INCLUDES = "GitLab includes"
GITLAB_COMPONENTS = "GitLab components"
AZURE_REPOSITORIES = "Azure Pipelines repositories"
AZURE_TASKS = "Azure Pipelines tasks"
PRE_COMMIT_HOOKS = "pre-commit hooks"
# Container images named at a version (`postgres:16`, `python:3.13-slim@sha256:…`).
GITHUB_IMAGES = "GitHub Actions images"
GITLAB_IMAGES = "GitLab images"
CIRCLECI_IMAGES = "CircleCI images"
AZURE_IMAGES = "Azure Pipelines images"
DOCKERFILE_IMAGES = "Dockerfile images"
COMPOSE_IMAGES = "Compose images"


def versioned_image(reference: str) -> bool:
    """Whether an image reference has a version an updater can move: a digest or a tag other than `latest`; not one
    built from variables (`${BASE}`)."""
    if "$" in reference or not reference.strip():
        return False
    if "@sha256:" in reference:
        return True
    _, _, tag = reference.rpartition("/")[2].partition(":")
    return bool(tag) and tag != "latest"


@dataclass(frozen=True, slots=True, kw_only=True)
class Updates(Fact):
    """An update bot's configuration of what it updates.

    Dependabot gives one per `updates` entry: its `ecosystem` and `directories` ("." for the root, or globs), not
    `enabled` when `switched_off` by a setting. Other updaters (Renovate) give one per file, with managers turned
    `on`, `off`, `only` those, or none (not `enabled`).
    """

    updater: str
    ecosystem: str = ""
    directories: tuple[str, ...] = (".",)
    on: tuple[str, ...] = ()
    off: tuple[str, ...] = ()
    only: tuple[str, ...] | None = None
    enabled: bool = True
    # The setting that switches a Dependabot entry off (`open-pull-requests-limit: 0`), as written (#867).
    switched_off: str = ""
    # A wait before adopting a release (Dependabot `cooldown`, Renovate `minimumReleaseAge`): "yes", "" for none,
    # or what it depends on (a preset from another repository).
    cooldown: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdatesNothing(Fact):
    """An update bot's configuration that updates nothing, such as an empty Dependabot file (upstream #480)."""

    updater: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Reused(Fact):
    """A versioned reference the project reuses, such as `circleci/node@5.1`."""

    kind: str
    reference: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BaseImage(Fact):
    """An image a Dockerfile builds from (`FROM ubuntu:24.04`), as written once its global `ARG`s are filled in."""

    reference: str


__all__ = [
    "AZURE_IMAGES",
    "AZURE_REPOSITORIES",
    "AZURE_TASKS",
    "CIRCLECI_IMAGES",
    "CIRCLECI_ORBS",
    "COMPOSE_IMAGES",
    "DOCKERFILE_IMAGES",
    "GITHUB_ACTIONS",
    "GITHUB_IMAGES",
    "GITLAB_COMPONENTS",
    "GITLAB_IMAGES",
    "GITLAB_PROJECT_INCLUDES",
    "PRE_COMMIT_HOOKS",
    "BaseImage",
    "Reused",
    "Updates",
    "UpdatesNothing",
    "versioned_image",
]
