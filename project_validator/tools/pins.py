"""Pinned tool versions in pre-commit config, requirements, pyproject.toml and package.json, as `PinnedTool` facts
(upstream #412).

A pre-commit hook takes its repository's `rev:`, or the version a `# frozen:` comment names beside a commit.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from project_validator import yaml_support
from project_validator.facts import Fact, Origin
from project_validator.facts.manifests import Unreadable, nested, read_json, read_toml
from project_validator.facts.pins import PinnedTool, exact, frozen_tags, hook_version
from project_validator.facts.settings import SettingsReader

_REQUIREMENT = re.compile(r"^\s*(?P<package>[A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*==\s*(?P<version>[^\s;#]+)", re.M)


def _pre_commit(path: str, text: str) -> Iterator[Fact]:
    try:
        config = yaml_support.load(text)
    except yaml_support.YamlError:
        return
    repos = config.get("repos") if isinstance(config, dict) else None
    frozen = frozen_tags(text)
    for repo in repos if isinstance(repos, list) else ():
        if not isinstance(repo, dict) or not isinstance(hooks := repo.get("hooks"), list):
            continue
        version = hook_version(repo.get("rev"), frozen)
        for hook in hooks if version else ():
            if isinstance(hook, dict) and hook.get("id"):
                yield PinnedTool(origin=Origin(path=path), package=str(hook["id"]), version=version)


def _requirements(path: str, text: str) -> Iterator[Fact]:
    for found in _REQUIREMENT.finditer(text):
        if version := exact(found["version"]):
            yield PinnedTool(origin=Origin(path=path), package=found["package"], version=version)


def _pyproject(path: str, text: str) -> Iterator[Fact]:
    """The `==` pins of `[project]` dependencies and optional dependencies, and of `[dependency-groups]`. None when
    it does not parse: `PYPROJECT_DEPENDENCIES` reports it unknown."""
    document = read_toml(text)
    if isinstance(document, Unreadable):
        return
    project = document.get("project")
    project = project if isinstance(project, dict) else {}
    optional, groups = project.get("optional-dependencies"), document.get("dependency-groups")
    lists = [
        project.get("dependencies"),
        *(optional.values() if isinstance(optional, dict) else ()),
        *(groups.values() if isinstance(groups, dict) else ()),
    ]
    for listed in lists:
        for written in listed if isinstance(listed, list) else ():
            yield from _requirements(path, written) if isinstance(written, str) else ()


def _package_json(path: str, text: str) -> Iterator[Fact]:
    """The exact pins of `devDependencies` and `dependencies`. None when it does not parse:
    `PACKAGE_JSON_DEPENDENCIES` reports it unknown."""
    manifest = read_json(text)
    for table in ("devDependencies", "dependencies"):
        listed = nested(manifest, table)
        for package, written in listed.items() if isinstance(listed, dict) else ():
            if isinstance(written, str) and (version := exact(written)) and not written.startswith("v"):
                yield PinnedTool(origin=Origin(path=path), package=package, version=version)


PRE_COMMIT_PINS = SettingsReader(
    name="pre-commit pins", files=(".pre-commit-config.yaml", ".pre-commit-config.yml"), read=_pre_commit
)
REQUIREMENT_PINS = SettingsReader(
    name="requirement pins",
    files=("*requirements*.txt", "requirements/*.txt", "*requirements*.in", "requirements/*.in"),
    read=_requirements,
)
PYPROJECT_PINS = SettingsReader(name="pyproject pins", files=("pyproject.toml",), read=_pyproject)
PACKAGE_JSON_PINS = SettingsReader(name="package.json pins", files=("package.json",), read=_package_json)
