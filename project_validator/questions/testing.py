"""The tests question: per language and unit, are there tests, and does CI run them?

Examples and test data are fixtures, not tests, unless CI runs tests there; a unit that takes all its code from
elsewhere has no code to test (upstream #482).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from project_validator.facts import Command, Facts
from project_validator.facts.paths import directory_of
from project_validator.facts.roles import fixture_directory
from project_validator.facts.structure import CodeElsewhere, Unit
from project_validator.facts.testing import RUNS, TEST, TestedThrough
from project_validator.facts.tools import ToolRun, names_test_paths, owner, within
from project_validator.questions import EVERY_KIND, Answer, Question, runs_of
from project_validator.questions.tooling import LanguageToolAnswers, ToolAnswer, aspect_answers, lending_units

_answers = aspect_answers(TEST, RUNS)


def _ran_in(path: str, directory: str, runs: Iterable[ToolRun]) -> bool:
    """Whether a test run in fixture `directory` reaches `path`, by running there or naming a path there."""
    return any(within(found, directory) and within(path, found) for run in runs for found in (*run.scope, *run.paths))


def _fixtures(answer: ToolAnswer, facts: Facts) -> tuple[str, ...]:
    """Test-defining files in examples or test data that no CI test run runs."""
    runs = runs_of(TEST, answer.language, answer.unit, facts, auxiliary=answer.auxiliary)
    return tuple(
        path
        for path in answer.definitions()
        if (directory := fixture_directory(path)) is not None and not _ran_in(path, directory, runs)
    )


def _selected(answer: ToolAnswer, facts: Facts) -> ToolAnswer:
    """`answer` with the test files no run selects, when every run of the unit names the paths it runs
    (`pytest tests/a`); a whole-suite run selects them all (docs/rules.md section 8, #889)."""
    runs = runs_of(TEST, answer.language, answer.unit, facts, auxiliary=answer.auxiliary)
    commands = {(command.origin, command.job): command for command in facts.of(Command)}
    # Only a runner reading its arguments as test paths selects by them: a build file defines Cabal's or Bazel's tests.
    if not runs or not all(
        run.paths and (command := commands.get((run.origin, run.job))) and names_test_paths(command) for run in runs
    ):
        return answer
    paths = tuple(found for run in runs for found in run.paths)
    unselected = tuple(path for path in answer.definitions() if not any(within(path, found) for found in paths))
    return replace(answer, unselected=unselected)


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
