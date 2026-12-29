"""Documents: the docs generator, changelog, CONTRIBUTING, CODEOWNERS and issue and pull request templates
(upstream #412)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import PurePosixPath

from emptyproof.about.detail import Detail
from emptyproof.ecosystems.documentation import GENERATORS
from emptyproof.facts import Facts
from emptyproof.facts.documents import (
    CHANGELOG,
    CODEOWNERS,
    CONTRIBUTING,
    DOXYGEN,
    ISSUE_TEMPLATE,
    PULL_REQUEST_TEMPLATE,
    ProjectDocument,
)
from emptyproof.facts.structure import project_formats

# Folders holding the project's own documents (not a subproject's).
_PLACES = frozenset({".", ".github", "docs"})
# Documents reported as missing.
_EXPECTED = ((CHANGELOG, "CHANGELOG"), (CONTRIBUTING, "CONTRIBUTING"), (CODEOWNERS, "CODEOWNERS"))


def _documents(facts: Facts) -> dict[str, list[ProjectDocument]]:
    found: dict[str, list[ProjectDocument]] = {}
    for document in facts.of(ProjectDocument):
        parent = PurePosixPath(document.origin.path).parent
        place = parent.parent if parent.name.upper() in ("ISSUE_TEMPLATE", "PULL_REQUEST_TEMPLATE") else parent
        if str(place).lower() in _PLACES:
            found.setdefault(document.kind, []).append(document)
    return found


def _changelog(changelogs: list[ProjectDocument]) -> str:
    first = changelogs[0]
    return f"{first.origin.path}, its latest entry {first.latest}" if first.latest else first.origin.path


def documents(facts: Facts) -> Iterator[Detail]:
    """The project's documents; nothing if it has none."""
    found = _documents(facts)
    generators = sorted(GENERATORS & project_formats(facts)) + (["Doxygen"] if DOXYGEN in found else [])
    words = [f"docs built with {', '.join(generators)}"] if generators else []
    if CHANGELOG in found:
        words.append(_changelog(found[CHANGELOG]))
    words += [document.origin.path for document in found.get(CONTRIBUTING, [])[:1]]
    words += [document.origin.path for document in found.get(CODEOWNERS, [])[:1]]
    if templates := len(found.get(ISSUE_TEMPLATE, [])):
        words.append(f"{templates} issue {'template' if templates == 1 else 'templates'}")
    if PULL_REQUEST_TEMPLATE in found:
        words.append("a pull request template")
    if not words:
        return
    if missing := [name for kind, name in _EXPECTED if kind not in found]:
        words.append(f"no {', '.join(missing)}")
    data = {kind: [document.origin.path for document in kept] for kind, kept in found.items()}
    yield Detail(
        group="Documents", subject="the project", text="; ".join(words), data={**data, "generators": generators}
    )


__all__ = ["documents"]
