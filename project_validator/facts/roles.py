"""Roles: what the code at a path is for (product, test, example, docs, tooling, benchmark, template, vendored),
from its directories. A role only names code; every role but `vendored` is the product's until `--auxiliary` names
it."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

# Code the project carries but did not write: minified bundles and vendor directories.
_MINIFIED = re.compile(r"[.-]min\.[^.]+$")
VENDOR_DIRECTORIES = (
    "third_party",
    "third-party",
    "thirdparty",
    "3rdparty",
    "external",
    "externals",
    "extern",
    "vendor",
    "vendored",
    "deps",
)
# The role of code below a directory with one of these names (see `role`).
_ROLES = {
    **dict.fromkeys(VENDOR_DIRECTORIES, "vendored"),
    # `t` and `xt` are Perl's test directories; `tst` is a common abbreviation (EnergyPlus). `unittests` and `e2e` hold
    # tests wherever the corpus has them (#720); `unittest` and `gtest` name the framework as often (its toolchain,
    # a bundled copy), and tell nothing.
    **dict.fromkeys(
        (
            "test",
            "tests",
            "unittests",
            "e2e",
            "tst",
            "testing",
            "testdata",
            "spec",
            "specs",
            "__tests__",
            "__test__",
            "fixtures",
            "t",
            "xt",
        ),
        "test",
    ),
    # Jest's spellings: `__fixtures__` is test data; `__mocks__` is test code (module mocks), judged as tests.
    **dict.fromkeys(("__fixtures__", "__mocks__"), "test"),
    # Projects and inputs a test suite runs on; a corpus is code a tool is tested on (upstream #235).
    **dict.fromkeys(("playground", "playgrounds", "inputs", "integration_test", "corpus"), "test"),
    **dict.fromkeys(
        ("fuzz", "fuzzing", "fuzz_test", "fuzz_tests", "fuzztest", "stress", "stress-test", "stress-tests"), "test"
    ),
    # `listings/`: a book's example programs.
    **dict.fromkeys(("example", "examples", "sample", "samples", "demo", "demos", "listings"), "example"),
    **dict.fromkeys(("doc", "docs", "documentation", "website"), "docs"),
    # `hack/`: Kubernetes maintainer scripts. `vendor-bin/`: tools installed by composer-bin-plugin.
    **dict.fromkeys(
        ("tool", "tools", "tooling", "scripts", "hack", "build_tools", "build-tools", "_tools", "vendor-bin"), "tooling"
    ),
    # Editor integrations a tool ships; not `editor/`, which is an editor's own code.
    **dict.fromkeys(("editors", "editor-integration"), "tooling"),
    # An IDE's alternative build beside the project's own.
    "visual_studio": "tooling",
    **dict.fromkeys(("bench", "benches", "benchmark", "benchmarks"), "benchmark"),
    # Dev-environment and CI-service folders: their code is product (docs/rules.md section 3); named apart, it is
    # auxiliary.
    **dict.fromkeys(
        (
            ".github",
            ".gitlab",
            ".gitlab-ci",
            ".circleci",
            ".azure-pipelines",
            ".buildkite",
            ".ci",
            ".devcontainer",
            ".vscode",
            ".idea",
            ".husky",
        ),
        "ci",
    ),
    # Files rendered before use (Helm manifests, Jinja pages): not well formed as they are.
    **dict.fromkeys(("template", "templates", "blueprint", "blueprints"), "template"),
}
# Names that tell a role only at the top of the project (`ci/`, `script/`, .NET Arcade's `eng/`); deeper, they are
# code of their own (`packages/ci`).
_TOP_LEVEL_ROLES = dict.fromkeys(("ci", "script", "eng"), "tooling")
# Roles told by a directory name's first or last word (`tests-build`, `clap_bench`). A last word `test` does not
# count: a testing library (`bloc_test`) is a product.
_WORDS = {
    "tests": "test",
    **dict.fromkeys(("example", "examples"), "example"),
    **dict.fromkeys(("bench", "benchmark", "benchmarks"), "benchmark"),
}
_WORD_BREAK = re.compile(r"[-_]")
# Roles `--auxiliary` may name (see `project_validator.facts.auxiliary`); vendored code is never judged.
AUXILIARY = frozenset({"test", "example", "docs", "tooling", "benchmark", "ci"})
# Roles auxiliary without a flag: none. Tests are auxiliary as test units; examples, docs, tooling, benchmarks and the
# code of CI and dev-environment folders are product (docs/rules.md section 3).
DEFAULT_AUXILIARY: frozenset[str] = frozenset()
# Roles of units that are not the product's: tests. Project templates (a generator's scaffold) are product in their
# target language (docs/rules.md section 4, #811).
AUXILIARY_UNITS = frozenset({"test"})


# Source root directories: below them, directory names are the code's own (`com/example/App.java`), except test
# directories (`src/test/resources`).
_SOURCE_ROOTS = frozenset({"src", "lib", "source", "sources", "main", "include", "pkg", "internal", "app"})
# Includes Gradle's `src/testFixtures`; parts are compared in lower case.
_TESTS_BELOW_SOURCE_ROOTS = frozenset(
    {
        "test",
        "tests",
        "unittests",
        "e2e",
        "testdata",
        "test-data",
        "test_data",
        "__tests__",
        "__test__",
        "fixtures",
        "testfixtures",
        "__fixtures__",
        "__mocks__",
    }
)


# Test data directories: projects in them are test inputs, not the repository's projects (vite's playground/).
_FIXTURE_DIRECTORIES = frozenset(
    {"fixtures", "__fixtures__", "testdata", "test-data", "test_data", "inputs", "corpus", "playground", "playgrounds"}
)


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
    "DEFAULT_AUXILIARY",
    "ROLE_NAMES",
    "VENDOR_DIRECTORIES",
    "fixture_data",
    "fixture_directory",
    "loose_example",
    "role",
]
