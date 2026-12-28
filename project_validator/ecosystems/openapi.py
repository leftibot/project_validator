"""OpenAPI and AsyncAPI descriptions: YAML or JSON files whose top-level key is `openapi`, `swagger` or `asyncapi`.

Asked: CI lints each description against its specification (spectral, redocly, vacuum, ...); it declares its
specification and `info.version` (Swagger 2.0 warns); its examples are checked (by lint rules or contract tests); and
OpenAPI descriptions are checked for breaking changes (`oasdiff breaking`). AsyncAPI's `diff` never fails, so
compatibility is not asked of it."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import PurePosixPath

from project_validator.core import Project
from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.declaration import Declaration, Declares, declaring
from project_validator.facts.expansion import Action
from project_validator.facts.manifests import read_mapping
from project_validator.facts.schema import (
    compatibility_checked,
    compatibility_checker,
    example_checker,
    examples_checked,
    names_examples,
    validated,
    validator,
)
from project_validator.facts.settings import file_reader
from project_validator.facts.tools import (
    Condition,
    Definition,
    Tool,
    all_of,
    combined,
    defined_by,
    starts,
    when,
    with_option,
)

OPENAPI, ASYNCAPI = "OpenAPI", "AsyncAPI"
OPENAPI_ONLY, ASYNCAPI_ONLY = frozenset({OPENAPI}), frozenset({ASYNCAPI})
API_FORMATS = OPENAPI_ONLY | ASYNCAPI_ONLY

# The top-level key with a version: YAML at column one (`openapi: 3.1.0`) or JSON indented once. Not a schema
# property named `openapi`, nor Redocly's `openapi:` theme section.
_VERSIONED = r"\s*:\s*['\"]?\d"
_DESCRIBES = {
    OPENAPI: re.compile(
        rf"^(?:openapi|swagger){_VERSIONED}|^\s{{0,4}}\"(?:openapi|swagger)\"{_VERSIONED}", re.MULTILINE
    ),
    ASYNCAPI: re.compile(rf"^asyncapi{_VERSIONED}|^\s{{0,4}}\"asyncapi\"{_VERSIONED}", re.MULTILINE),
}
_DESCRIPTION_SUFFIXES = (".yaml", ".yml", ".json")


def _described(project: Project) -> Iterator[tuple[str, str]]:
    """(path, format) of each YAML or JSON file that is an API description, by its top-level key."""
    for path in project.files():
        if PurePosixPath(path).suffix in _DESCRIPTION_SUFFIXES:
            head = project.read_head(path)
            yield from ((path, name) for name, key in _DESCRIBES.items() if key.search(head))


def _descriptions_in(name: str) -> Callable[[Project], Iterator[str]]:
    return lambda project: (path for path, found in _described(project) if found == name)


API_ECOSYSTEM = Ecosystem(
    label="OpenAPI/AsyncAPI",
    links={"AsyncAPI": "https://www.asyncapi.com/", "OpenAPI": "https://www.openapis.org/"},
    kind="format",
    languages=API_FORMATS,
    locate=_described,
    ci_programs=(
        ("spectral",),
        ("spectral-cli",),
        ("redocly",),
        ("@redocly/cli",),
        ("vacuum",),
        ("swagger-cli",),
        ("asyncapi",),
        ("schemathesis",),
        ("dredd",),
        ("oasdiff",),
        ("openapi-diff",),
    ),
    ci_usage=re.compile(r"(?<![\w-])(?:spectral-action|oasdiff-action)\b"),
)


# --- Declaration ----------------------------------------------------------------------------------------------------

_SUPERSEDED = {"swagger": "Swagger 2.0 is superseded by OpenAPI 3.0"}


def _read_description(*keys: str) -> Callable[[str], Declaration | None]:
    """A description's specification version (top-level key) and `info.version`; nothing if it does not parse."""

    def read(text: str) -> Declaration | None:
        if (document := read_mapping(text)) is None:
            return None
        key = next((key for key in keys if key in document), keys[0])
        info = document.get("info")
        version = info.get("version") if isinstance(info, dict) else None
        return declaring({key: document.get(key), "info.version": version}, outdated=_SUPERSEDED.get(key))

    return read


OPENAPI_DECLARES = Declares(
    format=OPENAPI,
    what="version (openapi) and info.version",
    find=_descriptions_in(OPENAPI),
    read=_read_description("openapi", "swagger"),
)
ASYNCAPI_DECLARES = Declares(
    format=ASYNCAPI,
    what="version (asyncapi) and info.version",
    find=_descriptions_in(ASYNCAPI),
    read=_read_description("asyncapi"),
)


# --- Linting --------------------------------------------------------------------------------------------------------


def _linter(
    name: str,
    languages: frozenset[str],
    how: str,
    runs: Condition,
    rules: Definition | None = None,
    *,
    examples: bool = False,
) -> Tool:
    """A linter that validates and lints API descriptions, and checks their `examples` when its rules do."""
    tools = [
        validator(name=name, languages=languages, how=how, validates=when(runs, validated)),
        analyzer(name=name, languages=languages, how=how, analyses=when(runs, analysed), rules=rules),
    ]
    if examples:
        tools.append(example_checker(name=name, languages=languages, how=how, checks=when(runs, examples_checked)))
    return combined(*tools)


SPECTRAL_SETTINGS = file_reader(
    "spectral", (".spectral.yaml", ".spectral.yml", ".spectral.json", ".spectral.js", ".spectral.mjs", ".spectral.cjs")
)
# spectral does nothing without a ruleset (`extends: spectral:oas`); npx runs the package as spectral-cli.
SPECTRAL = _linter(
    "spectral",
    API_FORMATS,
    "spectral lint <description> (with a .spectral.yaml ruleset; or stoplightio/spectral-action)",
    starts(("spectral", "lint"), ("spectral-cli", "lint")),
    defined_by(files=(SPECTRAL_SETTINGS.name,), default=False),
    examples=True,
)
REDOCLY_SETTINGS = file_reader("redocly", ("redocly.yaml", ".redocly.yaml", "redocly.yml", ".redocly.yml"))
REDOCLY = _linter(
    "redocly",
    OPENAPI_ONLY,
    "redocly lint <description>",
    starts(("redocly", "lint"), ("@redocly/cli", "lint"), ("openapi", "lint")),
    defined_by(files=(REDOCLY_SETTINGS.name,)),
    examples=True,
)
VACUUM = _linter("vacuum", OPENAPI_ONLY, "vacuum lint <description>", starts(("vacuum", "lint")), examples=True)
SWAGGER_CLI = _linter(
    "swagger-cli", OPENAPI_ONLY, "swagger-cli validate <description>", starts(("swagger-cli", "validate"))
)
OPENAPI_GENERATOR = _linter(
    "openapi-generator",
    OPENAPI_ONLY,
    "openapi-generator-cli validate -i <description>",
    starts(("openapi-generator", "validate"), ("openapi-generator-cli", "validate")),
)
_ASYNCAPI_VALIDATE = starts(("asyncapi", "validate"))
# Run over an examples directory, the AsyncAPI CLI checks the examples.
ASYNCAPI_CLI = combined(
    _linter("asyncapi", ASYNCAPI_ONLY, "asyncapi validate <description>", _ASYNCAPI_VALIDATE),
    example_checker(
        name="asyncapi",
        languages=ASYNCAPI_ONLY,
        how="asyncapi validate examples/<description>",
        checks=when(all_of(_ASYNCAPI_VALIDATE, names_examples), examples_checked),
    ),
)

# Contract tests run the real API against its description, checking every example and more.
SCHEMATHESIS = example_checker(
    name="schemathesis",
    languages=OPENAPI_ONLY,
    how="schemathesis run <description> --url <base url> (or st run)",
    checks=when(starts(("schemathesis", "run"), ("st", "run")), examples_checked),
)
DREDD = example_checker(
    name="dredd",
    languages=OPENAPI_ONLY,
    how="dredd <description> <base url>",
    checks=when(starts(("dredd",)), examples_checked),
)

# --- Compatibility --------------------------------------------------------------------------------------------------

# `oasdiff breaking` fails on breaking changes; `diff` and `changelog` only report. openapi-diff fails only when told.
OASDIFF = compatibility_checker(
    name="oasdiff",
    languages=OPENAPI_ONLY,
    how="oasdiff breaking <main branch's description> <description> (or oasdiff/oasdiff-action/breaking)",
    checks=when(starts(("oasdiff", "breaking")), compatibility_checked),
)
OPENAPI_DIFF = compatibility_checker(
    name="openapi-diff",
    languages=OPENAPI_ONLY,
    how="openapi-diff <main branch's description> <description> --fail-on-incompatible",
    checks=when(
        all_of(starts(("openapi-diff",)), with_option("--fail-on-incompatible", "--fail-on-changed")),
        compatibility_checked,
    ),
)


def _oasdiff_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`oasdiff/oasdiff-action/breaking` runs `oasdiff breaking` on its `base` and `revision` inputs."""
    return (("oasdiff", "breaking", inputs.get("base", ""), inputs.get("revision", "")),)


OASDIFF_ACTION = Action(name="oasdiff/oasdiff-action/breaking", runs=_oasdiff_action)

SPECTRAL_ACTION = Action(
    name="stoplightio/spectral-action",
    runs=lambda inputs: (("spectral", "lint", *inputs.get("file_glob", "*.yaml").split()),),
)
