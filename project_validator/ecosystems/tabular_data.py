"""Tabular data: Frictionless Data Packages, Table Schemas and the CSV tables they describe, recognised by descriptor
name or a Data Package `$schema`/`profile`. Tables are data, never sources.

Asked: CI validates tables against their schemas (`frictionless validate`, csvlint with a schema, goodtables), and each
package or resource descriptor declares its profile and `name`. A `dvc.yaml` alone has no schema, so it recognises
nothing. The other schema practices of #85 are not yet built."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from project_validator.core import Project
from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.declaration import Declaration, Declares, declaring
from project_validator.facts.expansion import Action
from project_validator.facts.licenses import declared_license_reader
from project_validator.facts.manifests import nested, read_mapping
from project_validator.facts.schema import validated, validator
from project_validator.facts.tools import all_of, starts, when, with_option

DATA_PACKAGE = "Data Package"
DATA_PACKAGE_ONLY = frozenset({DATA_PACKAGE})

_PACKAGE_NAMES = frozenset({"datapackage.json", "datapackage.yaml", "datapackage.yml"})
_DESCRIPTOR_NAMES = _PACKAGE_NAMES | {"tableschema.json", "tableschema.yaml"}
_DESCRIPTOR_SUFFIXES = (".json", ".yaml", ".yml")
# A top-level `$schema` naming a datapackage.org profile (v2), or a `profile` such as "tabular-data-package" or a
# specs.frictionlessdata.io URL (v1), in JSON or YAML. Nested ones do not count.
_PROFILE = re.compile(
    r"^(?:\{\s*)?\s{0,4}[\"']?(?:\$schema|profile)[\"']?\s*:\s*[\"']?"
    r"(?:https?://(?:specs\.)?(?:datapackage\.org|frictionlessdata\.io)/|(?:tabular-)?data-(?:package|resource)\b"
    r"|table-schema\b)",
    re.MULTILINE,
)


# A package's or a resource's profile (not a Table Schema's, which names no `name`).
_PACKAGE_PROFILE = re.compile(r"(?:tabular-)?data-?(?:package|resource)\b")


def package_descriptors(project: Project) -> Iterator[str]:
    """Each `datapackage.json` (or `.yaml`), and each JSON or YAML file with a package or resource profile."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _PACKAGE_NAMES:
            yield path
        elif name.endswith(_DESCRIPTOR_SUFFIXES) and name not in _DESCRIPTOR_NAMES:
            head = project.read_head(path)
            if _PROFILE.search(head) and _PACKAGE_PROFILE.search(head):
                yield path


def _read_descriptor(text: str) -> Declaration | None:
    """A descriptor's profile (`$schema` or v1 `profile`) and `name`; nothing if it does not parse to an object."""
    if (descriptor := read_mapping(text)) is None:
        return None
    profile = descriptor.get("$schema", descriptor.get("profile"))
    return declaring({"profile": profile, "name": descriptor.get("name")})


DATA_PACKAGE_DECLARES = Declares(
    format=DATA_PACKAGE, what="profile ($schema) and name", find=package_descriptors, read=_read_descriptor
)


def data_package_project(project: Project) -> frozenset[str]:
    """Whether the project has Data Package descriptors (by name, or a Data Package `$schema`/`profile`); a CSV
    alone does not count."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _DESCRIPTOR_NAMES:
            return DATA_PACKAGE_ONLY
        if name.endswith(_DESCRIPTOR_SUFFIXES) and _PROFILE.search(project.read_head(path)):
            return DATA_PACKAGE_ONLY
    return frozenset()


TABULAR_DATA_ECOSYSTEM = Ecosystem(
    label="Tabular data",
    links={"Data Package": "https://datapackage.org/"},
    kind="format",
    languages=DATA_PACKAGE_ONLY,
    detect=data_package_project,
    ci_programs=(("frictionless",), ("goodtables",), ("csvlint",)),
    ci_usage=re.compile(r"(?<![\w-])frictionlessdata/(?:frictionless-ci|repository)\b"),
)


# --- Validation -----------------------------------------------------------------------------------------------------

# `frictionless validate` validates tables against their schemas; `describe` and `extract` only read them.
FRICTIONLESS = validator(
    name="frictionless",
    languages=DATA_PACKAGE_ONLY,
    how="frictionless validate datapackage.json (or frictionlessdata/frictionless-ci)",
    validates=when(starts(("frictionless", "validate")), validated),
)
GOODTABLES = validator(
    name="goodtables",
    languages=DATA_PACKAGE_ONLY,
    how="goodtables validate datapackage.json",
    validates=when(starts(("goodtables", "validate")), validated),
)
# Without `--schema`, csvlint only checks that a CSV is well formed.
CSVLINT = validator(
    name="csvlint",
    languages=DATA_PACKAGE_ONLY,
    how="csvlint --schema=<table schema> <table>",
    validates=when(all_of(starts(("csvlint",)), with_option("--schema", "-s")), validated),
)


def _frictionless_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """frictionless-ci validates an inquiry or the packages, resources or tables its globs name; else every package."""
    sources = [inputs[name] for name in ("inquiry", "packages", "resources", "tables") if inputs.get(name)]
    return (("frictionless", "validate", *(sources or ["datapackage.json"])),)


FRICTIONLESS_CI = Action(name="frictionlessdata/frictionless-ci", runs=_frictionless_action)
FRICTIONLESS_REPOSITORY = Action(name="frictionlessdata/repository", runs=_frictionless_action)


def _data_package_licenses(text: str) -> str | None:
    """A Data Package descriptor's `licenses[].name`, as an SPDX OR expression."""
    entries = nested(read_mapping(text), "licenses")
    listed = entries if isinstance(entries, list) else ()
    names = [entry["name"] for entry in listed if isinstance(entry, dict) and isinstance(entry.get("name"), str)]
    return " OR ".join(names) or None


# A Data Package declares its license in its descriptor.
DATA_PACKAGE_LICENSE = declared_license_reader(
    name="datapackage.json licenses",
    files=tuple(sorted(_PACKAGE_NAMES)),
    languages=DATA_PACKAGE_ONLY,
    declared=_data_package_licenses,
)
