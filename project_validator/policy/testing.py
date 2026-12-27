"""Tests policy: the project has tests and CI runs them."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.facts.roles import fixture_directory
from project_validator.facts.tools import WEAKER
from project_validator.policy import both, either, unknown
from project_validator.policy import files as listed
from project_validator.questions import Answer
from project_validator.questions.tooling import ToolAnswer
from project_validator.words import counted


def _suggested_kinds(answer: ToolAnswer) -> list[str]:
    """The kinds of tests the suggestable runners run, each once; runners never suggested (pg_regress) add none."""
    suggested = (tool for tool in answer.known if any(tool.can.values()))
    return list(dict.fromkeys(kind for tool in suggested for kind in (tool.kinds or (tool.describe,)) if kind))


def judge_tests(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass when tests exist and CI runs them; tests CI never runs fail. Fixtures are listed, never counted."""
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped(f"no known test runner runs {answer.language}")
    files = answer.definitions()
    if not files and answer.unknown_definitions and not allow_unknown:
        return unknown("whether there are tests", answer.unknown_definitions, _add(answer))
    result = _found(answer, files, allow_unknown=allow_unknown) if files else _none_found(answer)
    said = f"fixtures, not tests (no CI test run runs them): {listed(answer.fixtures)}"
    return result.with_details(said) if answer.fixtures else result


def _none_found(answer: ToolAnswer) -> Result:
    """No tests: skipped for a unit with no code or one that is itself fixtures; otherwise fail."""
    if not answer.holds_code:
        return Result.skipped("holds no code to test")
    if answer.fixtures and fixture_directory(answer.unit, directory=True) is not None:
        return Result.skipped("its tests are fixtures, which no CI test run runs")
    kinds = _suggested_kinds(answer)
    refused = f"; not counted: {'; '.join(answer.placeholders)}" if answer.placeholders else ""
    message = f"no tests found ({either(kinds)}){refused}" if kinds else f"no tests found{refused}"
    return Result.failed(message, _add(answer))


def _add(answer: ToolAnswer) -> str:
    """Hint to add tests of the runners' kinds and run them in CI."""
    kinds = _suggested_kinds(answer)
    run = _run(answer)
    return f"add tests ({either(kinds)}), and {run}" if kinds else f"add tests, and {run}"


def _run(answer: ToolAnswer) -> str:
    """Hint to run the tests in CI with one of the language's runners."""
    # A runner CI runs, but weaker than it should (an image only built), is not suggested again.
    ways = answer.how(besides=(tool for tool, why in answer.advised() if why.startswith(WEAKER)))
    return f"run them in CI with {either(ways)}" if ways else "run them in CI"


_SELECT_ALL = "run every test file in CI: add the paths left out, or run the whole suite"


def _found(answer: ToolAnswer, files: tuple[str, ...], *, allow_unknown: bool) -> Result:
    through = f" through {', '.join(answer.through)}" if answer.through else ""
    found = f"{_kinds(answer) or 'tests'}{through}: {counted(len(files), 'file')}{_lent(answer)}"
    if answer.answer is Answer.YES and answer.unread_selection and not allow_unknown:
        return unknown("whether CI runs every test file", answer.unread_selection, _SELECT_ALL)
    # Allowed, only what was read is judged: the files it does not show run are left out, with why it may not know.
    if answer.answer is Answer.YES and answer.unselected:
        unselected = counted(len(answer.unselected), "test file")
        return Result.failed(
            f"{found}, run by {both(answer.providing())}, but no run selects {unselected}",
            *answer.unselected,
            *answer.unread_selection,
            _SELECT_ALL,
        )
    if answer.answer is Answer.YES:
        return Result.passed(f"{found}, run by {both(answer.providing())}")
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown("whether CI runs the tests", answer.unknowns, _run(answer))
    return Result.failed(f"{found}, but no CI configuration runs {either(answer.how())}", _run(answer))


def _lent(answer: ToolAnswer) -> str:
    """The units that lend the test files, when the unit has none of its own."""
    return f" in {', '.join(answer.lent_by)}" if answer.lent_by else ""


def _kinds(answer: ToolAnswer) -> str:
    """What the files found are, as their runners describe them (`busted specs (spec/**/*_spec.lua)`)."""
    defining = {name for name, paths in answer.defined if paths}
    kinds = (kind for tool in answer.known if tool.name in defining for kind in (tool.kinds or (tool.describe,)))
    return both(dict.fromkeys(kind for kind in kinds if kind))


__all__ = ["judge_tests"]
