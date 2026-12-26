"""License files and the licenses they hold, and the licenses manifests declare (`declared_license_reader`)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from project_validator.facts import Fact, Origin
from project_validator.facts.manifests import load_toml, nested
from project_validator.facts.settings import SettingsReader, parsed_reader

# A REUSE-style header (`SPDX-License-Identifier: MIT`) in a license file or a source.
SPDX_IDENTIFIER = re.compile(r"SPDX-License-Identifier:\s*([^\n*]+?)\s*(?:\*/|-->)?\s*$", re.MULTILINE)


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenseFile(Fact):
    """A license file and the SPDX identifiers of the licenses it holds (none when unrecognised).

    `note`: holds no license but says something about the license files beside it (CRAN's stub). `named`: licenses
    an unrecognised text names. `declaration`: names its licenses without their text (upstream #480). `preface`: the
    project's own text comes before the license (upstream #595). `based_on`: the license whose text it holds with a
    further condition of its own (#789); it then holds no recognised license.
    """

    licenses: frozenset[str]
    note: bool = False
    named: frozenset[str] = frozenset()
    declaration: bool = False
    preface: bool = False
    based_on: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class OtherHolders(Fact):
    """A source of the project's whose first lines name only copyright holders its root license files do not: maybe
    another project's code, product until named vendored (#721)."""

    holders: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class VendoredLicenseFile(Fact):
    """A vendored project's license file and the licenses it holds (shown, never judged)."""

    licenses: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class LicenseLink(Fact):
    """A link from the project's README to its license file."""

    target: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadmeLicense(Fact):
    """The licenses the project's README says it is under (upstream #595)."""

    licenses: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class DeclaredLicense(Fact):
    """A manifest (`Cargo.toml`, a `.csproj`) that declares the license as an SPDX expression."""

    expression: str
    languages: frozenset[str]


def declared_license_reader(
    *, name: str, files: tuple[str, ...], languages: frozenset[str], declared: Callable[[str], str | None]
) -> SettingsReader:
    """A reader of the SPDX license expression in manifests `files`; None when there is none or the file does not
    parse (its package manager reports that)."""

    def facts(path: str, expression: str | None) -> Iterator[Fact]:
        if expression:
            yield DeclaredLicense(origin=Origin(path=path), expression=expression, languages=languages)

    return parsed_reader(name=name, files=files, parse=declared, facts=facts)


def toml_license(table: str) -> Callable[[str], str | None]:
    """The `license = "<SPDX expression>"` string in a TOML manifest's `table`; the older `{text = ...}` form is no
    SPDX expression."""

    def declared(text: str) -> str | None:
        license_ = nested(load_toml(text), table, "license")
        return license_ if isinstance(license_, str) else None

    return declared


__all__ = [
    "SPDX_IDENTIFIER",
    "DeclaredLicense",
    "LicenseFile",
    "LicenseLink",
    "OtherHolders",
    "ReadmeLicense",
    "VendoredLicenseFile",
    "declared_license_reader",
    "toml_license",
]
