"""The tests question: per language and unit, are there tests, and does CI run them?

Test data's test files are fixtures, not tests, unless CI runs tests there; an example's are tests, as the
product's are (docs/rules.md section 3, #714). A unit that takes all its code from elsewhere has no code to test
(upstream #482).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.facts import Command, Facts, Origin, resolved
from project_validator.facts.arguments import positional, starts_with
from project_validator.facts.paths import directory_of, joined
from project_validator.facts.roles import fixture_directory
from project_validator.facts.structure import CodeElsewhere, Unit
from project_validator.facts.testing import RUNS, TEST, LoadsTests, TestedThrough
from project_validator.facts.tools import ToolRun, names_test_paths, owner, within
from project_validator.questions import EVERY_KIND, Answer, Question, runs_of
from project_validator.questions.tooling import LanguageToolAnswers, ToolAnswer, aspect_answers, lending_units

_answers = aspect_answers(TEST, RUNS)


def _ran_in(path: str, directory: str, runs: Iterable[ToolRun]) -> bool:
    """Whether a test run in fixture `directory` reaches `path`, by running there or naming a path there."""
    return any(within(found, directory) and within(path, found) for run in runs for found in (*run.scope, *run.paths))


def _fixtures(answer: ToolAnswer, facts: Facts) -> tuple[str, ...]:
    """Test-defining files in test data that no CI test run runs."""
    # Named code alone keeps the runs only it reaches (`auxiliary`), and tests-run is never asked of it.
    runs = runs_of(TEST, answer.language, answer.unit, facts, auxiliary=answer.auxiliary)  # pragma: no mutate (above)
    return tuple(
        path
        for path in answer.definitions()
        if (directory := fixture_directory(path)) is not None and not _ran_in(path, directory, runs)
    )


_DISCOVER_BELOW = policy_tables.load("tests")["discover_below"]


def _names_paths(run: ToolRun, commands: Mapping[tuple[Origin, str], Command]) -> bool:
    """Whether `run` names the test paths it runs, read (`pytest tests/a`) or not (`pytest "$SUITE"`, which may select
    any file the others leave out). Only a runner reading its arguments as test paths, or discovering tests below them
    (`policy/tests.toml`), selects by them, and one discovering with a pattern selects by that, below where it runs
    (`python -m unittest`): a build file defines CTest's, Cabal's or Bazel's tests."""
    command = commands.get((run.origin, run.job))
    if run.tool in _DISCOVER_BELOW:
        return bool(run.paths or run.unread or _pattern(run, command) or _modules(run, command))
    return bool((run.paths or run.unread) and command and names_test_paths(command))


def _discovery(run: ToolRun, command: Command | None) -> tuple[str, str]:
    """The pattern a runner discovering tests picks them by (`unittest discover -p 'test_x*.py'`), or its default when
    given none, and the folder it starts in when that is a variable, not read; ("", "") when it does not discover
    (`policy/tests.toml`)."""
    found = _DISCOVER_BELOW.get(run.tool)
    if found is None or command is None:
        return "", ""
    argv = resolved(command)
    if (subcommand := starts_with(argv, tuple(found["subcommand"]))) is None:
        # Given no argument the program discovers, as its subcommand does (`python -m unittest`).
        bare = found["bare"] and starts_with(argv, tuple(found["subcommand"][:1])) and not positional(argv)[0]
        return (found["default_pattern"], "") if bare else ("", "")
    words, options = positional(argv[len(subcommand) - 1 :], frozenset(found["with_values"]))
    at = found["pattern_position"]
    pattern = next(
        (options[option] for option in found["pattern"] if option in options),
        words[at] if len(words) > at else found["default_pattern"],
    )
    starts = (options[option] for option in found["start"] if option in options)
    return pattern, next(
        (start for start in starts if "$" in start), ""
    )  # pragma: no mutate (None for "" reads the same)


def _pattern(run: ToolRun, command: Command | None) -> str:
    """The pattern a runner discovering tests picks them by (see `_discovery`), else ""."""
    return _discovery(run, command)[0]


def _modules(run: ToolRun, command: Command | None) -> tuple[str, ...]:
    """The dotted names a runner that does not discover is given (`unittest tests.a.test_a.Shop.test_buy`): modules,
    classes or methods; paths are the run's own (`policy/tests.toml`)."""
    found = _DISCOVER_BELOW.get(run.tool)
    if found is None or command is None or _pattern(run, command):
        return ()
    words, _ = positional(resolved(command), frozenset(found["with_values"]))
    # A module, class or method's dotted name (`tests.a.test_a.Shop`).
    return tuple(word for word in words if all(part.isidentifier() for part in word.split(".")))


def _named_files(
    run: ToolRun, command: Command, files: tuple[str, ...], loading: frozenset[str]
) -> tuple[set[str], list[str]]:
    """The test files `run`'s dotted names select: a module's file, by the longest part naming one
    (`tests.a.test_a.Shop` is tests/a/test_a.py). A package (`tests.a`) runs its `__init__.py` alone, selecting no
    test file, unless that defines `load_tests` (`loading`); that, or a name naming neither, is not read."""
    selected: set[str] = set()
    unread: list[str] = []
    for name in _modules(run, command):
        parts = name.split(".")
        bases = [joined(command.directory, "/".join(parts[:at])) for at in range(len(parts), 0, -1)]
        if module := next(
            (f"{base}.py" for base in bases if f"{base}.py" in files), ""
        ):  # pragma: no mutate (None for "" reads the same)
            selected.add(module)
            continue
        package = next(
            (base for base in bases if any(within(path, base) for path in files)), ""
        )  # pragma: no mutate (None for "" reads the same)
        if not package or f"{package}/__init__.py" in loading:
            unread.append(f"which test files {name} names is not read")
    return selected, unread


def _unread(run: ToolRun, commands: Mapping[tuple[Origin, str], Command]) -> str:
    """Why which test files `run` selects is not read: a path not read, or a start folder or pattern that is a
    variable."""
    if run.unread:
        return f"which test files {run.unread} names is not read"
    pattern, start = _discovery(run, commands.get((run.origin, run.job)))
    if start:
        return f"which test files {start} names is not read"
    return f"which test files {run.tool}'s pattern {pattern} picks is not read" if "$" in pattern else ""


def _selects(run: ToolRun, path: str, commands: Mapping[tuple[Origin, str], Command]) -> bool:
    """Whether `run`, its paths read, selects test file `path`: it reaches it, and a pattern it discovers by matches the
    file's name (unittest's `fnmatch`). Discovering with no path, it reaches what it runs in."""
    pattern = _pattern(run, commands.get((run.origin, run.job)))
    if run.tool in _DISCOVER_BELOW and not pattern:
        # Not discovering, it runs the files it names: a folder is a package, whose `__init__.py` alone runs.
        return path in run.paths
    if not (run.paths or (pattern and not _unread(run, commands))) or not run.reaches(path):
        return False
    return not pattern or fnmatchcase(PurePosixPath(path).name, pattern)


def _by_name(
    runs: tuple[ToolRun, ...], commands: Mapping[tuple[Origin, str], Command], files: tuple[str, ...], facts: Facts
) -> tuple[set[str], list[str]]:
    """The test files the runs' dotted names (unittest's modules) select, and the names not read (`_named_files`).
    Each run is a command's (`tool_runs`)."""
    loading = frozenset(found.origin.path for found in facts.of(LoadsTests))
    selected: set[str] = set()
    unread: list[str] = []
    for run in runs:
        files_named, names = _named_files(run, commands[run.origin, run.job], files, loading)
        selected |= files_named
        unread.extend(names)
    return selected, unread


def _selected(answer: ToolAnswer, facts: Facts) -> ToolAnswer:
    """`answer` with the test files no run selects, when every run of the unit names the paths it runs
    (`pytest tests/a`); a whole-suite run selects them all (docs/rules.md section 8, #889)."""
    runs = runs_of(TEST, answer.language, answer.unit, facts, auxiliary=answer.auxiliary)
    commands = {(command.origin, command.job): command for command in facts.of(Command)}
    if not runs or not all(_names_paths(run, commands) for run in runs):
        return answer
    # A run whose paths are read selects what it reaches: below them or matching their globs, less what it excludes.
    files = answer.definitions()
    by_name, names = _by_name(runs, commands, files, facts)
    unselected = tuple(
        path for path in files if path not in by_name and not any(_selects(run, path, commands) for run in runs)
    )
    why = tuple(dict.fromkeys(filter(None, (*(_unread(run, commands) for run in runs), *names))))
    return replace(answer, unselected=unselected, unread_selection=why if unselected else ())


def _of_tests(answer: ToolAnswer, facts: Facts, elsewhere: frozenset[str]) -> ToolAnswer:
    """`answer` without fixtures among its test files, noting whether its unit holds code of its own."""
    fixtures = frozenset(_fixtures(answer, facts))
    kept = ((name, tuple(path for path in paths if path not in fixtures)) for name, paths in answer.defined)
    defined = tuple((name, paths) for name, paths in kept if paths)
    return replace(
        answer,
        defined=defined,
        lent_by=lending_units(defined, facts, answer.unit),
        fixtures=tuple(sorted(fixtures)),
        holds_code=answer.unit not in elsewhere,
    )


def _verdict(answers: Iterable[ToolAnswer]) -> Answer:
    verdicts = {answer.answer for answer in answers}
    return next((verdict for verdict in (Answer.YES, Answer.UNKNOWN) if verdict in verdicts), Answer.NO)


def _bound(answer: ToolAnswer, facts: Facts, units: tuple[str, ...]) -> list[TestedThrough]:
    """The native modules the answer's unit builds, with the tests that import each."""
    found = facts.where(TestedThrough, language=answer.language)
    return [module for module in found if owner(directory_of(module.origin.path), units) == answer.unit]


def _hosts(bound: list[TestedThrough], facts: Facts, units: tuple[str, ...]) -> list[ToolAnswer]:
    """The host languages' tests answers in the units holding the tests that import the modules."""
    tests = {path for module in bound for path in module.tests}
    owners = {owner(directory_of(path), units) for path in tests}
    languages = sorted({module.host for module in bound if module.tests})
    return [host for language in languages for host in _answers(language, facts).units if host.unit in owners]


def _defined(hosts: list[ToolAnswer], tests: set[str]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The host runners that define `tests`, each with those it defines."""
    found = ((name, tuple(sorted(tests & set(paths)))) for host in hosts for name, paths in host.defined)
    return tuple((name, kept) for name, kept in found if kept)


def _tested_by(answer: ToolAnswer, bound: list[TestedThrough], hosts: list[ToolAnswer]) -> ToolAnswer:
    """`answer` taking the hosts' tests of the modules `bound` as its own; unchanged if no host runner defines them."""
    defined = _defined(hosts, {path for module in bound for path in module.tests})
    if not defined:
        return answer
    return replace(
        answer,
        answer=_verdict(hosts),
        runs=tuple(ran for host in hosts for ran in host.runs),
        defined=defined,
        known=(*answer.known, *(tool for host in hosts for tool in host.known if tool not in answer.known)),
        unknowns=tuple(dict.fromkeys(unknown for host in hosts for unknown in host.unknowns)),
        through=tuple(sorted({module.module for module in bound if module.tests and module.module})),
    )


def _through(answer: ToolAnswer, facts: Facts) -> ToolAnswer:
    """`answer`, where a unit without tests builds a native module another language imports (a PyO3 crate): that
    language's tests importing it count as its tests (upstream #526); unknown when a module's name is unread."""
    if answer.definitions() or answer.unknown_definitions or not answer.holds_code:
        return answer
    units = tuple(unit.directory for unit in facts.of(Unit))
    bound = _bound(answer, facts, units)
    tested = _tested_by(answer, bound, _hosts(bound, facts, units))
    if tested is not answer:
        return tested
    unread = tuple(f"the name of the module {module.origin.path} builds" for module in bound if not module.module)
    return replace(answer, unknown_definitions=unread)


def tests(language: str, facts: Facts) -> LanguageToolAnswers:
    """Whether each unit has tests of `language`, and whether CI runs them."""
    found = _answers(language, facts)
    elsewhere = frozenset(fact.directory for fact in facts.of(CodeElsewhere))
    units = tuple(_through(_selected(_of_tests(answer, facts, elsewhere), facts), facts) for answer in found.units)
    return replace(found, units=tuple(_borrowed(answer, units) for answer in units))


def _borrowed(answer: ToolAnswer, units: tuple[ToolAnswer, ...]) -> ToolAnswer:
    """A unit whose tests are all in test units (Racket's X-test tests X and X-lib) takes their verdict and runs."""
    lenders = [found for found in units if found.unit in answer.lent_by]
    if not answer.lent_by or answer.answer is Answer.YES or len(lenders) != len(answer.lent_by):
        return answer
    runs = tuple(dict.fromkeys(ran for lender in lenders for ran in lender.runs))
    unknowns = tuple(dict.fromkeys(unknown for lender in lenders for unknown in lender.unknowns))
    # Every lender's tests must run: the weakest verdict among them.
    verdicts = {lender.answer for lender in lenders}
    verdict = next((found for found in (Answer.NO, Answer.UNKNOWN) if found in verdicts), Answer.YES)
    return replace(answer, answer=verdict, runs=runs, unknowns=(*answer.unknowns, *unknowns))


TESTS_QUESTION = Question(
    name="tests",
    description="Are there tests of each language in each unit, and does CI run them?",
    answer=tests,
    kinds=EVERY_KIND,
)

__all__ = ["TESTS_QUESTION", "tests"]
