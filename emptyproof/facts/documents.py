"""Contributor and user documents (changelog, CONTRIBUTING, CODEOWNERS, templates, Doxygen) (upstream #412). Shown,
never judged."""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.facts import Fact

CHANGELOG, CONTRIBUTING, CODEOWNERS = "changelog", "contributing", "codeowners"
ISSUE_TEMPLATE, PULL_REQUEST_TEMPLATE, DOXYGEN = "issue template", "pull request template", "Doxygen"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectDocument(Fact):
    """A project document of a given kind, with a changelog's latest version when it names one."""

    kind: str
    latest: str = ""


__all__ = [
    "CHANGELOG",
    "CODEOWNERS",
    "CONTRIBUTING",
    "DOXYGEN",
    "ISSUE_TEMPLATE",
    "PULL_REQUEST_TEMPLATE",
    "ProjectDocument",
]
