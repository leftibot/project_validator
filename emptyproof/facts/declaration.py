"""Whether each schema declares its dialect (`$schema`, `syntax`) and its own name (`$id`, `package`).

A declared dialect makes the schema read as meant; a declared name lets it be referred to. Each format's profile
defines a `Declares`; the `schema-declared` question and its policy judge.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass

from emptyproof.components import known
from emptyproof.core import Project
from emptyproof.facts import Fact, Facts, Origin
from emptyproof.facts.roles import role


@dataclass(frozen=True, slots=True, kw_only=True)
class Declaration:
    """What one schema declares (`$schema` -> dialect URL), what it is `missing`, and why it is `outdated` (a dialect
    older than 2019-09), if so."""

    declared: Mapping[str, str]
    missing: tuple[str, ...] = ()
    outdated: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Declares:
    """How one format's schemas declare themselves.

    `find` yields schema paths; `read` returns what one declares (None if unreadable: `data-wellformed` reports it).
    `what` names the declarations for messages; `waived` gives those the file's own configuration does not require (a
    buf module without `PACKAGE_DEFINED`).
    """

    format: str
    what: str
    find: Callable[[Project], Iterable[str]]
    read: Callable[[str], Declaration | None]
    waived: Callable[[Project, str], Iterable[str]] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SchemaDeclaration(Fact):
    """A schema and what it declares.

    `role` is the file's role: a test suite's schemas may be undeclared on purpose.
    """

    format: str
    what: str
    role: str = "product"
    declared: Mapping[str, str]
    missing: tuple[str, ...] = ()
    outdated: str | None = None

    @property
    def path(self) -> str:
        return self.origin.path


def known_declarers() -> tuple[Declares, ...]:
    """Every `Declares` a profile or a plugin defines."""
    return known(Declares)


def declared_formats() -> frozenset[str]:
    """The formats whose schemas declare themselves (computed on demand, as plugins add some)."""
    return frozenset(declares.format for declares in known_declarers())


def declaration_facts(project: Project, facts: Facts, declarers: Iterable[Declares]) -> Iterator[SchemaDeclaration]:
    """Each non-vendored schema of the project's formats, with what it declares."""
    from emptyproof.facts.structure import project_formats  # structure reads the profiles, which declare

    formats = project_formats(facts)
    for declares in declarers:
        if declares.format not in formats:
            continue
        for path in declares.find(project):
            if (found := role(path)) == "vendored" or (read := declares.read(project.read_text(path))) is None:
                continue
            yield SchemaDeclaration(
                origin=Origin(path=path),
                format=declares.format,
                what=declares.what,
                role=found,
                declared=read.declared,
                missing=_asked(read.missing, () if declares.waived is None else declares.waived(project, path)),
                outdated=read.outdated,
            )


def _asked(missing: tuple[str, ...], waived: Iterable[str]) -> tuple[str, ...]:
    waived = frozenset(waived)
    return tuple(name for name in missing if name not in waived)


def declaring(names: Mapping[str, object], *, outdated: str | None = None) -> Declaration:
    """A declaration from `names` (name -> value; None or empty when not declared)."""
    declared = {name: str(value) for name, value in names.items() if value not in (None, "")}
    return Declaration(
        declared=declared, missing=tuple(name for name in names if name not in declared), outdated=outdated
    )


__all__ = [
    "Declaration",
    "Declares",
    "SchemaDeclaration",
    "declaration_facts",
    "declared_formats",
    "declaring",
    "known_declarers",
]
