"""The test aspect of tools (see `project_validator.facts.tools`): a test runner's run runs the project's tests.

A `TestFiles` component says what a language's test files look like (`*_test.go` with `Test` functions); each match
is a `TestFile` fact. A runner's `Definition` says where its tests are defined: test files of its kinds, or a build
system's registrations (CTest's `add_test`). Runners are ordinary `Tool`s; `test_runner` and `tested` only spell them.
"""

from __future__ import annotations

import ast
import re
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache
from typing import Any

from project_validator import policy_tables
from project_validator.components import known
from project_validator.core import Project
from project_validator.facts import Command, Fact, Facts, Origin, Setting
from project_validator.facts.arguments import before_separator, given_options, option_values, positional, starts_with
from project_validator.facts.coverage import COVERAGE
from project_validator.facts.tools import RUNS, Claim, Definition, Run, Tool, aspect_tool, provided

TEST = "test"


@dataclass(frozen=True, slots=True, kw_only=True)
class TestFiles:
    """A kind of test file: a source whose path matches `path` and, if given, whose text `contains` a test."""

    name: str
    languages: frozenset[str]
    path: re.Pattern[str]
    contains: re.Pattern[str] | None = None
    # The languages the test files are written in, when not `languages` (a Helm chart's tests are YAML).
    written_in: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class TestFile(Fact):
    """A source file with tests in it, of the kind `kind`."""

    language: str
    kind: str


@dataclass(frozen=True, slots=True, kw_only=True)
class EmptyTests(Fact):
    """A test file whose tests all have empty bodies, so it holds no test (upstream #583)."""

    language: str
    kind: str


# A body of only white space and comments, from its `{` (`// }` closes nothing).
_EMPTY_BODY = re.compile(r"\{(?:\s|//[^\n]*+|/\*.*?\*/)*\}", re.DOTALL)
# What may stand between a test's parameters and its body: the rest of the signature, but no `=`, `;` or block.
_TO_BODY = re.compile(r"[^{};=]*")


@dataclass(frozen=True, slots=True)
class _Declaration:
    """How a framework declares a test (policy/tests.toml's `test_declarations`); no pattern means Python's parser."""

    languages: frozenset[str]
    pattern: re.Pattern[str] | None
    follows: bool


@cache
def _declarations() -> tuple[_Declaration, ...]:
    return tuple(
        _Declaration(
            frozenset(found["languages"]),
            None if found.get("python") else re.compile(found["declaration"]),
            bool(found.get("body_follows")),
        )
        for found in policy_tables.load("tests")["test_declarations"]
    )


def test_bodies(language: str, text: str) -> list[bool]:
    """Whether each test declared in `text` has an empty body (`#[test] fn t() {}`, `def test_t(): pass`)."""
    return [
        empty
        for declaration in _declarations()
        if language in declaration.languages
        for empty in (_python_bodies(text) if declaration.pattern is None else _braced_bodies(declaration, text))
    ]


def only_empty(language: str, text: str) -> bool:
    """Whether `text` declares tests and every one has an empty body."""
    bodies = test_bodies(language, text)
    return bool(bodies) and all(bodies)


def _braced_bodies(declaration: _Declaration, text: str) -> Iterator[bool]:
    """Whether each test's body is empty; one with no block right after its signature (`fun t() = runTest { … }`)
    has a body."""
    for found in declaration.pattern.finditer(text) if declaration.pattern else ():
        if declaration.follows:
            yield _EMPTY_BODY.match(text, found.end()) is not None
            continue
        signature = _signature_end(text, found.end())
        if signature is None:
            yield False
            continue
        between = _TO_BODY.match(text, signature)
        at = between.end() if between else signature
        yield text.startswith("{", at) and _EMPTY_BODY.match(text, at) is not None


def _signature_end(text: str, start: int) -> int | None:
    """Where the parameters opened at `start - 1` (or the next `(`) close; None when they don't."""
    at = text.find("(", start - 1)
    depth = 0
    for index in range(at, len(text)) if at >= 0 else ():
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        if depth == 0:
            return index + 1
    return None


def _python_bodies(text: str) -> Iterator[bool]:
    """Whether each pytest or unittest test's body is only `pass`, `...` or a docstring; unparsable source has none."""
    try:
        with warnings.catch_warnings():  # the project's code's warnings (an invalid escape) are not ours
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and (
            node.name.startswith("Test") or any(_test_case(base) for base in node.bases)
        ):
            yield from (_empty(found) for found in node.body if _test_function(found))
        elif _test_function(node):
            yield _empty(node)


def _test_case(base: ast.expr) -> bool:
    return (base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")).endswith("TestCase")


def _test_function(node: ast.stmt) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")


def _empty(function: ast.stmt) -> bool:
    body = function.body if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) else []
    return all(
        isinstance(statement, ast.Pass)
        or (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))
        for statement in body
    )


def known_test_files() -> tuple[TestFiles, ...]:
    return known(TestFiles)


def test_file_facts(project: Project, facts: Facts, kinds: Iterable[TestFiles]) -> Iterator[TestFile | EmptyTests]:
    """The non-vendored source files each kind of test file matches; one with only empty tests is `EmptyTests`
    (upstream #583)."""
    from project_validator.facts.structure import SourceFile  # structure reads profiles, which define test files

    kinds = tuple(kinds)
    for source in facts.of(SourceFile):
        if source.language is None or source.vendored:
            continue
        for kind in kinds:
            if source.language not in (kind.written_in or kind.languages) or not kind.path.search(source.path):
                continue
            text = project.read_text(source.path)
            if kind.contains is None or kind.contains.search(text):
                language = source.language if source.language in kind.languages else min(kind.languages)
                found = EmptyTests if only_empty(source.language, text) else TestFile
                yield found(origin=source.origin, language=language, kind=kind.name)


def tests_of(*kinds: str, own_runs: bool = False) -> Definition:
    """Tests defined by the test files of `kinds`. A separate test project's tests count for every unit; with
    `own_runs`, only where their own runner runs (type tests: no other runner runs them)."""
    names = frozenset(kinds)

    def found(facts: Facts) -> Iterator[str]:
        return (test.origin.path for test in facts.of(TestFile) if test.kind in names)

    def empty(facts: Facts) -> Iterator[tuple[str, str]]:
        return (
            (test.origin.path, f"{test.origin.path}: its tests have empty bodies")
            for test in facts.of(EmptyTests)
            if test.kind in names
        )

    return Definition(
        found=found,
        default=False,
        describe=" or ".join(kinds),
        kinds=tuple(kinds),
        from_test_units=True,
        placeholders=empty,
        own_runs=own_runs,
    )


def test_runner(
    *, name: str, languages: frozenset[str], how: str, runs: Claim, tests: Definition, reads: tuple[str, ...] = ()
) -> Tool:
    """A test runner: `how` to run it, and `tests`, where the tests it runs are defined."""
    return aspect_tool(TEST, RUNS, name=name, languages=languages, how=how, claims=runs, reads=reads, definition=tests)


def of_the_compiled_code(runner: Tool, languages: frozenset[str]) -> Tool:
    """`runner` as the test runner of compiled code in `languages` that its tests exercise (an R package's src/
    under R CMD check, upstream #276); never suggested for those languages."""
    return replace(runner, languages=languages, can={TEST: {RUNS: ""}})


@dataclass(frozen=True, slots=True, kw_only=True)
class NoTestSelected(Fact):
    """A CI command that selects no test, by a skip flag or a filter no test matches (upstream #477); or, `unread`, a
    filter not read (`-k 'not slow'`), which may select none (docs/rules.md section 8, #889).

    Its run of the tool's `aspects` (tests and their coverage) is inert, or unknown when `unread`, for `reason`."""

    job: str
    words: tuple[str, ...]
    reason: str
    aspects: frozenset[str] = frozenset({TEST, COVERAGE})
    unread: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class LoadsTests(Fact):
    """A Python package whose `__init__.py` (the origin) defines `load_tests`, unittest's hook, or imports: a run
    naming the package runs the TestCases its namespace holds (`from .a.test_a import Shop`), so what it loads is up
    to its code, not read (#889). A package doing neither runs the tests of its `__init__.py` alone."""


# unittest's load_tests protocol (a module-level `def load_tests(`), or an import that may bring TestCases in.
_LOAD_TESTS = re.compile(r"^(?:def load_tests\(|from\s+\S+\s+import\b|import\s)", re.MULTILINE)


def loading_packages(project: Project, facts: Facts) -> Iterator[LoadsTests]:
    """The Python packages whose `__init__.py` defines `load_tests` or imports."""
    from project_validator.facts.structure import SourceFile

    for source in facts.of(SourceFile):
        if source.path.rpartition("/")[2] == "__init__.py" and _LOAD_TESTS.search(project.read_text(source.path)):
            yield LoadsTests(origin=Origin(path=source.path))


def unselected(project: Project, facts: Facts) -> Iterator[NoTestSelected]:
    """The commands that select no test (policy/inert_commands.toml)."""
    text = cache(lambda: _source_text(project, facts))
    for command in facts.of(Command):
        if why := _skipped(command.words):
            yield NoTestSelected(origin=command.origin, job=command.job, words=command.words, reason=why)
        elif filtered := _filtered_out(command.words, text):
            why, unread = filtered
            yield NoTestSelected(origin=command.origin, job=command.job, words=command.words, reason=why, unread=unread)


def _from(words: tuple[str, ...], prefix: Iterable[str]) -> tuple[str, ...] | None:
    """`words` from where `prefix` starts, also after a launcher (`coverage run -m pytest`); None when absent."""
    prefix = tuple(prefix)
    return next((words[at:] for at in range(len(words)) if starts_with(words[at:], prefix) is not None), None)


def _skipped(words: tuple[str, ...]) -> str:
    """Why a command skips every test (`-DskipTests`), else ""."""
    for found in policy_tables.load("inert_commands")["selects_no_test"]:
        if (argv := _from(words, found["program"])) is not None:
            given = set(given_options(argv))
            if option := next((str(option) for option in found["options"] if option in given), None):
                return f"{found['why']} ({option})"
    return ""


def _filtered_out(words: tuple[str, ...], text: Callable[[], tuple[str, ...]]) -> tuple[str, bool] | None:
    """Why a command's test filter selects no test (one word no source file holds), or may select none (one not
    read: True); else None."""
    for found in policy_tables.load("inert_commands")["test_filters"]:
        if (argv := _from(words, found["program"])) is None:
            continue
        if (filtered := _filter(argv, found)) is None:
            # A command is one runner's: no later entry matches it.
            continue  # pragma: no mutate
        given, value = filtered
        if (word := re.fullmatch(found["pattern"], value)) is None:
            return f"which tests {given} selects is not read", True
        if not any(word[1].lower() in part for part in text()):
            return f"no test's name matches {given}", False
    return None


def _filter(argv: tuple[str, ...], found: Mapping[str, Any]) -> tuple[str, str] | None:
    """A test runner's filter in `argv`, as given and its value (by option or first positional before `--`); None when
    none."""
    if option := found.get("option"):
        values = option_values(argv, option)
        return (f"{option} {values[-1]}", values[-1]) if values else None
    before = before_separator(argv)
    words, _ = positional(before[len(found["program"]) - 1 :], frozenset(found["with_values"]))
    return (words[0], words[0]) if words else None


def _source_text(project: Project, facts: Facts) -> tuple[str, ...]:
    """The lower-cased paths and texts of non-vendored, non-data source files, where test names are written."""
    from project_validator.ecosystems import formats
    from project_validator.facts.structure import SourceFile

    data = formats()
    sources = [
        source.path
        for source in facts.of(SourceFile)
        if source.language and source.language not in data and not source.vendored
    ]
    return tuple(part.lower() for path in sources for part in (path, project.read_text(path)))


@dataclass(frozen=True, slots=True, kw_only=True)
class NativeModule(Fact):
    """Native code built into a module that another language imports, such as a pybind11 module or PyO3 crate.

    `module` is None when its name could not be read."""

    language: str
    host: str
    module: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Binder:
    """How a `manager` manifest builds a native module: whether it `builds` one (a crate depending on PyO3), and its
    `module` name (None when unreadable)."""

    manager: str
    language: str
    host: str
    builds: Callable[[str], bool]
    module: Callable[[str], str | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class TestedThrough(Fact):
    """The test files of another language that import a native module, and so test its code (upstream #526).

    `module` is None when the module's name could not be read; whether any test imports it is then unknown."""

    language: str
    host: str
    module: str | None
    tests: tuple[str, ...] = ()


def known_binders() -> tuple[Binder, ...]:
    return known(Binder)


# How a test file of each host language imports a module, by the module's name.
_IMPORTS: Mapping[str, Callable[[str], re.Pattern[str]]] = {
    "Python": lambda module: re.compile(rf"^[ \t]*(?:from|import)[ \t]+{re.escape(module)}\b", re.MULTILINE),
}


def _bound(project: Project, facts: Facts, binders: Iterable[Binder]) -> Iterator[NativeModule]:
    """The native modules the manifests of each binder's package manager build."""
    from project_validator.facts.dependencies import Declared

    for binder in binders:
        for manifest in facts.where(Declared, manager=binder.manager):
            if binder.builds(text := project.read_text(manifest.origin.path)):
                module = binder.module(text)
                yield NativeModule(origin=manifest.origin, language=binder.language, host=binder.host, module=module)


def native_module_tests(project: Project, facts: Facts, binders: Iterable[Binder]) -> Iterator[TestedThrough]:
    """For each native module, the test files of its host that import it."""
    for native in (*facts.of(NativeModule), *_bound(project, facts, binders)):
        imports = _IMPORTS[native.host](native.module) if native.module is not None else None
        tests = (
            ()
            if imports is None
            else tuple(
                test.origin.path
                for test in facts.where(TestFile, language=native.host)
                if imports.search(project.read_text(test.origin.path))
            )
        )
        yield TestedThrough(
            origin=native.origin, language=native.language, host=native.host, module=native.module, tests=tests
        )


def tested(*, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(TEST, RUNS, read=read, heuristic=heuristic)


__all__ = [
    "RUNS",
    "TEST",
    "Binder",
    "LoadsTests",
    "NativeModule",
    "NoTestSelected",
    "TestFile",
    "TestFiles",
    "TestedThrough",
    "known_binders",
    "known_test_files",
    "loading_packages",
    "native_module_tests",
    "of_the_compiled_code",
    "test_file_facts",
    "test_runner",
    "tested",
    "tests_of",
    "unselected",
]
