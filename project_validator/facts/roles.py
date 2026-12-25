"""Roles: what the code at a path is for (product, test, example, docs, tooling, benchmark, ci, template, vendored),
from its directories (policy/roles.toml). A role only names code: vendored code is never judged, and test units are
auxiliary (`AUXILIARY_UNITS`); every other role is the product's until `--auxiliary` names it."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from project_validator import policy_tables

_TABLE = policy_tables.load("roles")
# Minified bundles: code the project carries but did not write, like a vendor directory's.
_MINIFIED = re.compile(r"[.-]min\.[^.]+$")
VENDOR_DIRECTORIES = tuple(_TABLE["directories"]["vendored"])


def _by_name(table: dict[str, list[str]]) -> dict[str, str]:
    """Each directory name's role, from a table of each role's names (policy/roles.toml)."""
    return {name: found for found, names in table.items() for name in names}


# The role of code below a directory with one of these names (see `role`).
_ROLES = _by_name(_TABLE["directories"])
_TOP_LEVEL_ROLES = _by_name(_TABLE["top_level"])
_WORDS = _by_name(_TABLE["words"])
_WORD_BREAK = re.compile(r"[-_]")
# Roles `--auxiliary` may name (see `project_validator.facts.auxiliary`); vendored code is never judged.
AUXILIARY = frozenset({"test", "example", "docs", "tooling", "benchmark", "ci"})
# Roles of units that are not the product's: tests. Project templates (a generator's scaffold) are product in their
# target language (docs/rules.md section 4, #811).
AUXILIARY_UNITS = frozenset({"test"})


_SOURCE_ROOTS = frozenset(_TABLE["source_roots"]["roots"])
_TESTS_BELOW_SOURCE_ROOTS = frozenset(_TABLE["source_roots"]["tests_below"])
_FIXTURE_DIRECTORIES = frozenset(_TABLE["fixtures"]["directories"])


def fixture_data(path: str) -> bool:
    """Whether `path` is below a test data directory (`tests/fixtures/`)."""
    return any(part.lower() in _FIXTURE_DIRECTORIES for part in PurePosixPath(path).parts)


def fixture_directory(path: str, *, directory: bool = False) -> str | None:
    """The outermost examples or test data directory holding `path`, if any: tests there are not the project's."""
    parts = PurePosixPath(path).parts if directory else PurePosixPath(path).parts[:-1]
    example = role(path, directory=directory) == "example"
    for end in range(1, len(parts) + 1):
        found = "/".join(parts[:end])
        if parts[end - 1].lower() in _FIXTURE_DIRECTORIES or (example and role(found, directory=True) == "example"):
            return found
    return None


def loose_example(path: str, unit: str) -> bool:
    """Whether `path` is an example's file inside a non-example `unit` (`examples/perlcriticrc`), excluding an
    example's tests."""
    tests = any(_named_role(part.lower()) == "test" for part in PurePosixPath(path).parts[:-1])
    return role(path) == "example" and role(unit, directory=True) != "example" and not tests


def _named_role(part: str) -> str | None:
    """The role a directory name tells (`tests`, `tests-build`, `foo_bench`), if any."""
    if part in _ROLES:
        return _ROLES[part]
    words = _WORD_BREAK.split(part)
    if len(words) < 2:
        return None
    first = "test" if words[0] == "test" else _WORDS.get(words[0])
    return first or _WORDS.get(words[-1])


# Maven and Gradle wrapper scripts: another project's code, like a minified bundle (upstream #483).
_WRAPPERS = frozenset({"mvnw", "mvnw.cmd", "gradlew", "gradlew.bat"})


def _vendored(posix: PurePosixPath, parts: list[str], directory: bool) -> bool:
    name = posix.name
    return _in_vendor_directory(parts) or (not directory and (name in _WRAPPERS or bool(_MINIFIED.search(name))))


def _in_vendor_directory(parts: list[str]) -> bool:
    """Whether a vendor directory holds the path, outside a test directory, where `vendor` holds tests (upstream
    #188)."""
    for part in parts:
        if _ROLES.get(part) == "vendored":
            return True
        if _named_role(part) == "test" or not {"test", "tests"}.isdisjoint(_WORD_BREAK.split(part)):
            return False
    return False


def role(path: str, *, directory: bool = False) -> str:
    """What the code at `path` is for.

    `vendored` first; else the outermost telling directory above any source root. Below a source root only a test
    directory tells. A `directory`'s own name tells first (`internal/tools`).
    """
    posix = PurePosixPath(path)
    parts = [part.lower() for part in (posix.parts if directory else posix.parts[:-1])]
    if _vendored(posix, parts, directory):
        return "vendored"
    # A unit directory is told by its own name first (`internal/tools`, a Go tools module).
    if directory and parts and (own := _named_role(parts[-1])):
        return own
    if parts and parts[0] in _TOP_LEVEL_ROLES:
        return _TOP_LEVEL_ROLES[parts[0]]
    for index, part in enumerate(parts):
        if part in _SOURCE_ROOTS:
            return "test" if _TESTS_BELOW_SOURCE_ROOTS.intersection(parts[index + 1 :]) else "product"
        if found := _named_role(part):
            # A vendor directory here is inside a test directory (see `_in_vendor_directory`).
            return "test" if found == "vendored" else found
    return "product"


# Each role in words.
ROLE_NAMES = {
    "product": "the product",
    "test": "tests",
    "example": "examples",
    "docs": "documentation",
    "tooling": "tooling",
    "benchmark": "benchmarks",
    "ci": "CI and dev-environment code",
    "template": "templates",
    "vendored": "vendored code",
}


__all__ = [
    "AUXILIARY",
    "AUXILIARY_UNITS",
    "ROLE_NAMES",
    "VENDOR_DIRECTORIES",
    "fixture_data",
    "fixture_directory",
    "loose_example",
    "role",
]
