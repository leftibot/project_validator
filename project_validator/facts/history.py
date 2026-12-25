"""The repository's git history, tags and package version (upstream #412). Shown, never judged.

Windows count back from the last commit, not today, so results are reproducible. A shallow clone's age is unknown,
not guessed.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from project_validator.core import Project
from project_validator.facts import Fact, Origin
from project_validator.facts.settings import SettingsReader, parsed_reader
from project_validator.facts.versions import Declares

_ORIGIN = Origin(path=".", at=("git",))
# The recent-activity window, back from the last commit.
YEAR = timedelta(days=365)


@dataclass(frozen=True, slots=True, kw_only=True)
class History(Fact):
    """The repository's commit history: its age, and its commits, authors and signatures in the last year.

    `first` is "" in a shallow clone. The `recent` fields cover the year before the last commit.
    """

    shallow: bool
    commits: int
    first: str
    last: str
    recent: int
    authors: int
    top_share: float
    signed: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Tag(Fact):
    """A git tag and its date (an annotated tag's, else its commit's)."""

    name: str
    date: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PackageVersion(Fact):
    """The package version a manifest declares."""

    version: str


def package_version_reader(*, name: str, files: tuple[str, ...], declares: Declares) -> SettingsReader:
    """A reader of package version (`declares`) from manifests `files`; nothing from one that does not parse."""

    def facts(path: str, found: list[str]) -> Iterator[Fact]:
        return (PackageVersion(origin=Origin(path=path), version=version) for version in found if version)

    return parsed_reader(
        name=name, files=files, parse=lambda text: [version for version, _pinned in declares(text)], facts=facts
    )


def top_manifests[F: Fact](found: Iterable[F]) -> list[F]:
    """The facts of the manifests nearest the root (a monorepo's top package)."""
    facts = list(found)
    depth = min((fact.origin.path.count("/") for fact in facts), default=0)
    return [fact for fact in facts if fact.origin.path.count("/") == depth]


def _recent(project: Project, since: str) -> tuple[int, Counter[str], int]:
    """Commits since `since`: the count, per-author counts, and how many carry a `gpgsig` header (unverified)."""
    raw = project.git("log", f"--since={since}", "--pretty=raw", "HEAD") or ""
    authors: Counter[str] = Counter()
    commits = signed = 0
    for line in raw.splitlines():
        if line.startswith("commit "):
            commits += 1
        elif line.startswith("author ") and (found := re.search(r"<([^>]*)>", line)):
            authors[found[1].lower()] += 1
        elif line.startswith("gpgsig"):
            signed += 1
    return commits, authors, signed


def _tags(project: Project) -> Iterator[Tag]:
    listed = project.git("for-each-ref", "refs/tags", "--format=%(refname:short)%09%(creatordate:short)") or ""
    for line in listed.splitlines():
        name, _, date = line.partition("\t")
        if name:
            yield Tag(origin=Origin(path=".", at=("tags", name)), name=name, date=date)


def history_facts(project: Project) -> Iterator[Fact]:
    """The checkout's history and tags; nothing unless the project root is a git checkout."""
    last = project.git("log", "-1", "--format=%cI", "HEAD")
    if not last:
        return
    shallow = project.shallow()
    since = (datetime.fromisoformat(last) - YEAR).isoformat()
    recent, authors, signed = _recent(project, since)
    roots = (project.git("log", "--max-parents=0", "--format=%cs", "HEAD") or "").split()
    yield History(
        origin=_ORIGIN,
        shallow=shallow,
        commits=int(project.git("rev-list", "--count", "HEAD") or 0),
        first="" if shallow else min(roots, default=""),
        last=last[:10],
        recent=recent,
        authors=len(authors),
        top_share=round(max(authors.values(), default=0) / recent, 4) if recent else 0.0,
        signed=signed,
    )
    yield from _tags(project)


__all__ = [
    "YEAR",
    "History",
    "PackageVersion",
    "Tag",
    "history_facts",
    "package_version_reader",
    "top_manifests",
]
