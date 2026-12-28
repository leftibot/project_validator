"""License question: which licenses do the license files hold, and does each manifest declare the nearest one's?

The project's own license files are at its root and in REUSE's `LICENSES/`. A manifest is compared with the license
files of its directory or the nearest one above that has any (a monorepo member may hold its own). Manifests in
vendored code, test fixtures or `--auxiliary` code are not compared.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from project_validator.facts import Facts
from project_validator.facts.auxiliary import selectors
from project_validator.facts.licenses import DeclaredLicense, LicenseFile, LicenseLink, ReadmeLicense
from project_validator.facts.roles import role
from project_validator.facts.structure import Unit
from project_validator.questions import Answer, LanguageAnswers, Question, answer_dict
from project_validator.tools.licenses import (
    BUNDLED_NOTES,
    DECLARED_IN_PLACE_OF_A_FILE,
    REUSE_DIRECTORY,
    base_identifier,
    identifiers_in,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Mismatch:
    """A manifest declaring `declared`, which differs from the `licenses` its nearest license files hold."""

    manifest: str
    declared: str
    licenses: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenseAnswer:
    """The project's license files with their licenses (none when unrecognised), and the mismatched manifests.

    Yes when license files exist, all are recognised and matched, and each license only named has its text elsewhere.
    """

    language: str
    unit: str = "."
    answer: Answer
    files: tuple[tuple[str, frozenset[str]], ...] = ()
    mismatches: tuple[Mismatch, ...] = ()
    # License files that only name licenses whose text no other license file holds (upstream #480).
    names_only: tuple[tuple[str, frozenset[str]], ...] = ()
    # With no root license file: those of the project's units (a monorepo's packages).
    packages: tuple[tuple[str, frozenset[str]], ...] = ()
    # Licenses the manifests declare (`GPL-2.0-or-later` refines a text that only says GPL-2.0).
    declared: frozenset[str] = frozenset()
    # Those declared where the ecosystem uses a manifest in place of a license file (such as Dist::Zilla's dist.ini).
    in_place: frozenset[str] = frozenset()
    # Each root manifest declaring a license, with its expression: the project's own declaration.
    declarations: tuple[tuple[str, str], ...] = ()
    # The README stating the project's licenses, with them (upstream #595).
    readme: tuple[tuple[str, frozenset[str]], ...] = ()
    # License files whose license text follows a project preface (upstream #595).
    prefaced: tuple[str, ...] = ()
    # Own license files holding a license with a further condition, and that license (#789).
    based_on: tuple[tuple[str, str], ...] = ()

    def licenses(self) -> frozenset[str]:
        """The license files' licenses, each as refined by a manifest (`GPL-2.0-or-later`) where one does."""
        found = frozenset().union(*(licenses for _, licenses in self.files))
        return frozenset(
            next((declared for declared in self.declared if _comparable(frozenset({declared})) == {spdx}), spdx)
            for spdx in found
        )

    def packages_licenses(self) -> frozenset[str]:
        return frozenset().union(*(licenses for _, licenses in self.packages))

    def unrecognised(self) -> tuple[str, ...]:
        """The license files holding no license known, nor one with a further condition."""
        amended = {path for path, _ in self.based_on}
        return tuple(path for path, licenses in self.files if not licenses and path not in amended)

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            files={path: sorted(licenses) for path, licenses in self.files},
            mismatches=[
                {"manifest": found.manifest, "declared": found.declared, "licenses": sorted(found.licenses)}
                for found in self.mismatches
            ],
        )


def _comparable(identifiers: frozenset[str]) -> frozenset[str]:
    """Drop `-only`/`-or-later` for comparison: a license text does not say which."""
    return frozenset(base_identifier(spdx) for spdx in identifiers)


def _directory(file: LicenseFile) -> str:
    """The directory a license file licenses (for REUSE's `LICENSES/`, its parent)."""
    parent = PurePosixPath(file.origin.path).parent
    return str(parent.parent if parent.name == REUSE_DIRECTORY else parent)


def _nearest(path: str, files: tuple[LicenseFile, ...]) -> frozenset[str]:
    """The licenses of the license files nearest to `path`, ignoring bundled-component notes (`BUNDLED_NOTES`)."""
    by_directory: dict[str, set[str]] = {}
    for file in (found for found in files if PurePosixPath(found.origin.path).name not in BUNDLED_NOTES):
        by_directory.setdefault(_directory(file), set()).update(file.licenses)
    for directory in PurePosixPath(path).parents:
        if (found := by_directory.get(str(directory))) is not None:
            return frozenset(found)
    return frozenset()


def _own(files: tuple[LicenseFile, ...], linked: frozenset[str]) -> tuple[LicenseFile, ...]:
    """The project's own license files: at its root or linked from its README; notes are dropped when others hold a
    license."""
    root = [file for file in files if _directory(file) == "." or file.origin.path in linked]
    if any(file.licenses for file in root):
        root = [file for file in root if not file.note]
    return tuple(root)


def _held(file: LicenseFile, declarations: tuple[frozenset[str], ...]) -> frozenset[str]:
    """The licenses `file` holds: those recognised, else those of a declaration whose every license it names."""
    if file.licenses or not file.named:
        return file.licenses
    named = next((found for found in declarations if _comparable(found) <= file.named), None)
    return named or frozenset()


def _names_only(own: tuple[LicenseFile, ...]) -> tuple[tuple[str, frozenset[str]], ...]:
    """The files of `own` that only name licenses (`SPDX-License-Identifier: MIT`) whose text no other file holds."""
    texts = _comparable(frozenset().union(*(file.licenses for file in own if not file.declaration)))
    return tuple(
        (file.origin.path, file.licenses)
        for file in own
        if file.declaration and not _comparable(file.licenses) <= texts
    )


def license_answer(facts: Facts, language: str | None = None) -> LicenseAnswer:
    """The project's answer, comparing the manifests of `language` (default: every language)."""
    files = tuple(facts.of(LicenseFile))
    declarations = tuple(identifiers_in(fact.expression) for fact in facts.of(DeclaredLicense))
    own_files = _own(files, frozenset(link.target for link in facts.of(LicenseLink)))
    own = tuple((file.origin.path, _held(file, declarations)) for file in own_files)
    mismatches = _mismatches(facts, language, files)
    names_only = _names_only(own_files)
    licensed = bool(own) and all(licenses for _, licenses in own) and not mismatches and not names_only
    return LicenseAnswer(
        language=language or "",
        answer=Answer.YES if licensed else Answer.NO,
        files=own,
        mismatches=mismatches,
        names_only=names_only,
        packages=_packages(facts, files, own),
        prefaced=tuple(file.origin.path for file in own_files if file.preface),
        based_on=tuple((file.origin.path, file.based_on) for file in own_files if file.based_on),
        **_said(facts),
    )


def _mismatches(facts: Facts, language: str | None, files: tuple[LicenseFile, ...]) -> tuple[Mismatch, ...]:
    """Each manifest of `language` declaring another license than its nearest license files hold."""
    return tuple(
        Mismatch(manifest=fact.origin.path, declared=fact.expression, licenses=licenses)
        for fact in _compared(facts, language)
        if (licenses := _nearest(fact.origin.path, files))
        and _comparable(identifiers_in(fact.expression)) != _comparable(licenses)
    )


def _said(facts: Facts) -> dict[str, Any]:
    """What the project says of its license outside license files: manifests, in-place declarations, the README."""
    return {
        "declared": _declared(facts, lambda path: True),
        "in_place": _declared(facts, lambda path: PurePosixPath(path).name in DECLARED_IN_PLACE_OF_A_FILE),
        "declarations": tuple(
            (fact.origin.path, fact.expression) for fact in _compared(facts, None) if "/" not in fact.origin.path
        ),
        "readme": tuple((fact.origin.path, fact.licenses) for fact in facts.of(ReadmeLicense)),
    }


def _declared(facts: Facts, where: Callable[[str], bool]) -> frozenset[str]:
    """The identifiers declared by compared manifests (any language) whose path satisfies `where`."""
    return frozenset(
        spdx for fact in _compared(facts, None) if where(fact.origin.path) for spdx in identifiers_in(fact.expression)
    )


def _compared(facts: Facts, language: str | None) -> Iterator[DeclaredLicense]:
    """The manifests (of `language`, or all) to compare: not in vendored code, tests or `--auxiliary` code."""
    named = selectors(facts)
    return (
        fact
        for fact in facts.of(DeclaredLicense)
        if (language is None or language in fact.languages)
        and role(fact.origin.path) not in ("vendored", "test")
        and not named.matching(fact.origin.path, None)
    )


def _packages(
    facts: Facts, files: tuple[LicenseFile, ...], own: tuple[tuple[str, frozenset[str]], ...]
) -> tuple[tuple[str, frozenset[str]], ...]:
    """With no root license file (`own`), the license files of the project's units (a monorepo's packages)."""
    if own:
        return ()
    units = {unit.directory for unit in facts.of(Unit)} - {"."}
    return tuple((file.origin.path, file.licenses) for file in files if _directory(file) in units)


def licenses(language: str, facts: Facts) -> LanguageAnswers[LicenseAnswer]:
    return LanguageAnswers(language=language, units=(license_answer(facts, language),))


LICENSE_QUESTION = Question(
    name="license",
    description="Which licenses do the license files hold, and does each manifest of the language declare them?",
    answer=licenses,
)

__all__ = ["LICENSE_QUESTION", "LicenseAnswer", "Mismatch", "license_answer", "licenses"]
