"""Files of a kind some checks skip that names alone do not show (Rust build-time code; docs/rules.md section 4): an
ecosystem's reader finds them from its build files. `policy/skipped_files.toml` says which checks skip each kind."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from project_validator.components import known
from project_validator.core import Project
from project_validator.facts import Fact, Facts, Origin


@dataclass(frozen=True, slots=True, kw_only=True)
class SkippableFile(Fact):
    """A source file of `kind` (a kind `policy/skipped_files.toml` names), its origin."""

    kind: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SkippableReader:
    """How an ecosystem finds the files of `kind`, from the project and the facts found so far."""

    kind: str
    files: Callable[[Project, Facts], Iterable[str]]


def skippable_facts(project: Project, facts: Facts) -> Iterator[SkippableFile]:
    """The files each known reader finds."""
    for reader in known(SkippableReader):
        for path in dict.fromkeys(reader.files(project, facts)):
            yield SkippableFile(origin=Origin(path=path), kind=reader.kind)


__all__ = ["SkippableFile", "SkippableReader", "skippable_facts"]
