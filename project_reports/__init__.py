"""The project reports: an opt-in list of open-source projects, scored every night (upstream #295), each with its own
report, history and next steps published to GitHub Pages (upstream #455).

`projects.toml` lists each project: its GitHub `owner/repo`, its `language` (an ecosystem label of the support
matrix), its `kind` (a library, an application or a tool: the index filters by kind and by size), and its
maintainers' `consent` (a link to their approval, or `"seed"` for the seed list until a maintainer confirms). It may
name a `branch` (else the default branch), `auxiliary` and `exclude` (as the CLI takes them) and a `license` when
GitHub can not tell which it is. Unlike the corpus, entries are not pinned: each
night evaluates the branch as it is, so the reports follow the projects.

- `project_reports.evaluation` fetches a project and scores it;
- `project_reports.history` keeps the nightly results and says what changed;
- `project_reports.site` renders the index, the project pages and the badges;
- `project_reports.rules` checks a new entry (the pull request preview).
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent
MANIFEST = ROOT / "projects.toml"
# The reference projects (#552): the ones reported on, the maintainer's choice, so no licence rule holds them back.
REFERENCE = ROOT.parent / "corpus" / "reference.toml"
SEED = "seed"
# What a project is, as its entry declares: the index filters by it.
KINDS = ("library", "application", "tool")
LIBRARY = KINDS[0]
_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """A project in the project reports."""

    name: str
    language: str
    consent: str
    kind: str = LIBRARY
    branch: str | None = None
    auxiliary: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    license: str | None = None

    @property
    def url(self) -> str:
        return f"https://github.com/{self.name}"

    @property
    def slug(self) -> str:
        return self.name.replace("/", "--")

    @property
    def seed(self) -> bool:
        return self.consent == SEED


_FIELDS = frozenset(Entry.__dataclass_fields__)


class ManifestError(ValueError):
    pass


def _entry(listed: dict[str, object], *, lenient: bool = False) -> Entry:
    unknown = sorted(set(listed) - _FIELDS)
    if unknown:
        raise ManifestError(
            f"{listed.get('name', '?')}: unknown {'field' if len(unknown) == 1 else 'fields'} {', '.join(unknown)}"
        )
    try:
        return Entry(
            name=str(listed["name"]),
            language=str(listed["language"]),
            kind=str(listed["kind"] if "kind" in listed or not lenient else LIBRARY),
            consent=str(listed["consent"]),
            branch=str(listed["branch"]) if "branch" in listed else None,
            auxiliary=tuple(str(item) for item in _list(listed.get("auxiliary", []))),
            exclude=tuple(str(item) for item in _list(listed.get("exclude", []))),
            license=str(listed["license"]) if "license" in listed else None,
        )
    except KeyError as missing:
        raise ManifestError(f"{listed.get('name', '?')}: missing {missing.args[0]}") from None


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ManifestError(f"expected a list, not {value!r}")
    return value


def parse(text: str, *, lenient: bool = False) -> list[Entry]:
    """The entries a manifest's text lists. `lenient` reads one from before a field was required (the base branch's,
    which a pull request's check compares with): a missing `kind` is a library's."""
    try:
        listed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ManifestError(f"projects.toml does not parse: {error}") from None
    return [_entry(entry, lenient=lenient) for entry in listed.get("project", [])]


def entries(manifest: Path = MANIFEST) -> list[Entry]:
    """The projects reported on, as `projects.toml` lists them."""
    return parse(manifest.read_text(encoding="utf-8"))


def reference_names(manifest: Path = REFERENCE) -> frozenset[str]:
    """The reference projects' names, as `corpus/reference.toml` lists them (#971)."""
    listed = tomllib.loads(manifest.read_text(encoding="utf-8")).get("project", [])
    return frozenset(str(project["name"]) for project in listed)


def by_name(names: Iterable[str], listed: Iterable[Entry]) -> list[Entry]:
    """The listed entries `names` select; every name must be listed."""
    wanted = set(names)
    selected = [entry for entry in listed if entry.name in wanted]
    if missing := wanted - {entry.name for entry in selected}:
        raise KeyError(f"not in the project reports: {', '.join(sorted(missing))}")
    return selected
