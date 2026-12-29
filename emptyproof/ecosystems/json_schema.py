"""JSON Schema: `*.schema.json` files, or JSON whose top-level `$schema` names json-schema.org, judged as a format.

CI should validate documents against the schemas, format them, check their examples and check them for breaking
changes. Each schema should name its dialect and `$id`; a dialect older than 2019-09 warns.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import PurePosixPath

from emptyproof.core import Project
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import ActionStep, Command, Facts, resolved
from emptyproof.facts.arguments import program, starts_with
from emptyproof.facts.declaration import Declaration, Declares, SchemaDeclaration, declaring
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.manifests import load_json
from emptyproof.facts.schema import (
    compatibility_checked,
    compatibility_checker,
    example_checker,
    examples_checked,
    names_examples,
    validated,
    validator,
)
from emptyproof.facts.tools import Condition, Run, Tool, all_of, any_of, combined, defined_by, starts, when
from emptyproof.tools.prettier import prettier_tool

JSON_SCHEMA = "JSON Schema"
JSON_SCHEMA_ONLY = frozenset({JSON_SCHEMA})

_SCHEMA_NAME = re.compile(r"\.schema\.json$")
# A top-level `$schema` (indented once at most, or on the opening line); a nested one does not count.
_SCHEMA_DIALECT = re.compile(r'^(?:\{\s*)?\s{0,4}"\$schema"\s*:\s*"https?://json-schema\.org/', re.MULTILINE)


def is_json_schema(text: str) -> bool:
    """Whether a JSON file's top-level `$schema` names a JSON Schema dialect, making it a schema whatever its name."""
    return _SCHEMA_DIALECT.search(text) is not None


def json_schemas(project: Project) -> Iterator[str]:
    """The project's JSON Schemas; a `$schema` naming another schema (a tool's configuration) marks an instance."""
    for path in project.files():
        name = PurePosixPath(path).name
        if _SCHEMA_NAME.search(name) or (name.endswith(".json") and is_json_schema(project.read_head(path))):
            yield path


JSON_SCHEMA_ECOSYSTEM = Ecosystem(
    label="JSON Schema",
    links={"JSON Schema": "https://json-schema.org/"},
    kind="format",
    languages=JSON_SCHEMA_ONLY,
    locate=lambda project: ((path, JSON_SCHEMA) for path in json_schemas(project)),
    ci_programs=(("check-jsonschema",), ("ajv",), ("jsonschema",), ("jv",), ("json-schema-diff",)),
)


# --- Declaration ----------------------------------------------------------------------------------------------------

# Drafts before 2019-09.
_OLD_DRAFT = re.compile(r"draft-0[3467]\b")


def _read_schema(text: str) -> Declaration | None:
    """A schema's dialect (`$schema`) and `$id` (`id` in draft-04 and before); None unless it parses as an object."""
    try:
        schema = load_json(text)
    except (json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(schema, dict):
        return None
    dialect = schema.get("$schema")
    old = _OLD_DRAFT.search(dialect) if isinstance(dialect, str) else None
    identifier = schema.get("$id", schema.get("id") if old else None)
    return declaring(
        {"$schema": dialect, "$id": identifier if isinstance(identifier, str) else None},
        outdated=f"{old[0]} is older than 2019-09" if old else None,
    )


JSON_SCHEMA_DECLARES = Declares(
    format=JSON_SCHEMA, what="dialect ($schema) and $id", find=json_schemas, read=_read_schema
)


# --- Validation -----------------------------------------------------------------------------------------------------


def _validator(name: str, how: str, validates: Condition, how_examples: str, checks: Condition) -> Tool:
    """A validator of documents, which also checks the schemas' examples when run on them."""
    return combined(
        validator(name=name, languages=JSON_SCHEMA_ONLY, how=how, validates=when(validates, validated)),
        example_checker(name=name, languages=JSON_SCHEMA_ONLY, how=how_examples, checks=when(checks, examples_checked)),
    )


# A validator run on an `examples` directory checks examples; `ajv test` asserts each is `--valid` or `--invalid`.
CHECK_JSONSCHEMA = _validator(
    "check-jsonschema",
    "check-jsonschema --schemafile <schema> <documents>",
    starts(("check-jsonschema",)),
    "check-jsonschema --schemafile <schema> examples/valid/*.json",
    all_of(starts(("check-jsonschema",)), names_examples),
)
# `ajv validate` and `ajv test` check documents; `ajv compile` does not. npx runs it as ajv-cli.
_AJV_TEST = starts(("ajv", "test"), ("ajv-cli", "test"))
_AJV_VALIDATE = starts(("ajv", "validate"), ("ajv-cli", "validate"))
AJV = _validator(
    "ajv",
    "ajv validate -s <schema> -d <documents> (ajv-cli)",
    any_of(_AJV_VALIDATE, _AJV_TEST),
    "ajv test -s <schema> -d 'examples/valid/*.json' --valid (and -d 'examples/invalid/*.json' --invalid)",
    any_of(_AJV_TEST, all_of(_AJV_VALIDATE, names_examples)),
)
JSONSCHEMA_CLI = _validator(
    "jsonschema",
    "jsonschema -i <document> <schema>",
    starts(("jsonschema",)),
    "jsonschema -i examples/valid/<document> <schema>",
    all_of(starts(("jsonschema",)), names_examples),
)
JV = _validator(
    "jv",
    "jv <schema> <documents>",
    starts(("jv",)),
    "jv <schema> examples/valid/*.json",
    all_of(starts(("jv",)), names_examples),
)


# --- Compatibility --------------------------------------------------------------------------------------------------

# Two tools are called json-schema-diff: the npm package (draft-07 and before) and Sentry's Rust crate (Draft
# 2020-12). The job's install tells them apart: cargo or a Rust install action means the crate; anything else the npm
# package.
_DIFF = "json-schema-diff"
_RUST_INSTALLS = (("cargo", "install"), ("cargo", "binstall"), ("cargo-binstall",))
_RUST_ACTIONS = ("taiki-e/install-action",)
# npm package runners: these always run the npm json-schema-diff.
_NPM_RUNNERS = frozenset({"npx", "pnpx", "bunx"})
# Dialects the npm package cannot read.
_NPM_UNREADABLE = re.compile(r"json-schema\.org/draft/(2019-09|2020-12)/")


def _names_diff(words: Iterable[str]) -> bool:
    return any(word.split("@")[0] == _DIFF for word in words)


def _rust_crate(command: Command, facts: Facts) -> bool:
    """Whether `command`'s json-schema-diff is Sentry's crate: installed by cargo or a Rust action, not run by npm."""
    job = facts.where(Command, job=command.job)
    if any(other.origin in command.via and program(other.argv) in _NPM_RUNNERS for other in job):
        return False
    installed = any(starts_with(resolved(other), *_RUST_INSTALLS) and _names_diff(resolved(other)) for other in job)
    return installed or any(
        step.uses.split("@")[0] in _RUST_ACTIONS
        and _names_diff(str(step.inputs.get("tool", "")).replace(",", " ").split())
        for step in facts.where(ActionStep, job=command.job)
    )


def _npm_unreadable(facts: Facts) -> list[str]:
    """The project's JSON Schemas in a dialect the npm json-schema-diff cannot read."""
    return sorted(
        found.path
        for found in facts.where(SchemaDeclaration, format=JSON_SCHEMA)
        if _NPM_UNREADABLE.search(str(found.declared.get("$schema") or ""))
    )


def _npm_diff(command: Command, facts: Facts) -> Run | None:
    """The npm json-schema-diff; inert if a schema uses Draft 2019-09 or 2020-12, which it cannot read."""
    if starts_with(resolved(command), (_DIFF,)) is None or _rust_crate(command, facts):
        return None
    run = compatibility_checked()
    if unreadable := _npm_unreadable(facts):
        reason = f"the npm json-schema-diff cannot read Draft 2020-12 or 2019-09 schemas ({unreadable[0]})"
        return replace(run, inert=f"{reason}; Sentry's Rust json-schema-diff (cargo install json-schema-diff) can")
    return run


JSON_SCHEMA_DIFF_RUST = compatibility_checker(
    name=f"{_DIFF} (Rust)",
    languages=JSON_SCHEMA_ONLY,
    how="json-schema-diff <main branch's schema> <schema> (Sentry's crate: cargo install json-schema-diff)",
    checks=lambda command, facts: (
        compatibility_checked() if starts_with(resolved(command), (_DIFF,)) and _rust_crate(command, facts) else None
    ),
)
JSON_SCHEMA_DIFF = compatibility_checker(
    name=_DIFF,
    languages=JSON_SCHEMA_ONLY,
    how="npx json-schema-diff <main branch's schema> <schema> (draft-07 and before)",
    checks=_npm_diff,
)


# --- Formatting -----------------------------------------------------------------------------------------------------

# prettier and biome format JSON; the JavaScript profile reads their configuration.
PRETTIER = prettier_tool(JSON_SCHEMA_ONLY)
BIOME = format_tool(
    name="biome",
    languages=JSON_SCHEMA_ONLY,
    can={Enforcement.CHECK: "biome format . (or biome ci .)", Enforcement.APPLY: "biome format --write ."},
    formats=flagged(("biome", "format"), ("biome", "ci"), ("biome", "check"), applies=("--write", "--fix")),
    style=defined_by(files=("biome",)),
)
