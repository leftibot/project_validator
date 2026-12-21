"""Schema-declared policy: every schema (docs' and tooling's too) declares its dialect and identifier.

A superseded dialect warns; test-suite schemas are reported, not judged.
"""

from __future__ import annotations

from project_validator.core import Result
from project_validator.policy import files
from project_validator.questions import Answer
from project_validator.questions.declaration import DeclarationAnswer


def _files(count: int, format_: str) -> str:
    return f"{count} {format_} file{'s' * (count != 1)}"


def _own(count: int) -> str:
    return "its" if count == 1 else "their"


def judge_schema_declared(answer: DeclarationAnswer, *, allow_unknown: bool) -> Result:
    """Every judged schema declares what its format asks (`what`); never unknown, since the schemas are read here."""
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped(f"no {answer.language} file declares anything")
    noted = tuple(f"test data, not judged: {problem}" for problem in answer.test_problems)
    if answer.problems:
        paths = dict.fromkeys(problem.rsplit(": no ", 1)[0] for problem in answer.problems)
        undeclared = len(paths)
        verb = "does" if undeclared == 1 else "do"
        message = f"{_files(undeclared, answer.language)} {verb} not declare {_own(undeclared)} {answer.what}"
        declare = f"declare {answer.what} in {files(paths)}"
        return Result.failed(message, *answer.problems, *answer.outdated, declare, *noted)
    if not answer.declared:
        return Result.passed(f"no {answer.language} file to judge", *noted)
    count = len(answer.declared)
    message = f"{_files(count, answer.language)} declare{'s' * (count == 1)} {_own(count)} {answer.what}"
    if answer.outdated:
        old = len(answer.outdated)
        superseded = f"{_files(old, answer.language)} declare{'s' * (old == 1)} a superseded {answer.what.split()[0]}"
        dated = files(problem.split(": ")[0] for problem in answer.outdated)
        update = f"update {dated} to a current {answer.what.split()[0]}"
        return Result.warned(superseded, *answer.outdated, update, *noted, cause="core-only")
    return Result.passed(message, *noted)


__all__ = ["judge_schema_declared"]
