"""Function length policy: CI runs a tool that fails on a function over a limit (lizard, or a linter rule)."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.policy import either, skipped_or_unknown
from project_validator.policy import files as files_listed
from project_validator.questions import Answer
from project_validator.questions.tooling import ToolAnswer


def _hint(answer: ToolAnswer) -> str:
    return f"consider running in CI: {either(answer.how())}"


def _turned_off(answer: ToolAnswer) -> tuple[str, ...]:
    """Settings that turn the rule off on purpose, each advised to turn it back on rather than add a tool (#596)."""
    return tuple(f"{what}: turn it back on, with a limit" for what in answer.placeholders)


def _limited(answer: ToolAnswer) -> Result:
    # Name the files that define a limit (`.clang-tidy`), not those that only run the tool (a Rakefile).
    tools = (
        f"{name} ({files_listed(defined)})" if (defined := answer.definitions((name,))) else name
        for name in answer.providing()
    )
    return Result.passed(f"function length is limited with {', '.join(tools)}")


def _not_enabled(name: str) -> str:
    """Why a running tool does not limit: "eslint, but its max-lines-per-function rule is off or has no limit", or
    "lizard, but without a function length limit"."""
    host, separator, rule = name.partition("'s ")
    return (
        f"{host}, but its {rule} rule is off or has no limit"
        if separator
        else f"{name}, but without a function length limit"
    )


def _without_limits(answer: ToolAnswer, running: tuple[str, ...]) -> Result:
    """Fail: CI runs tools that could limit function length, but none with its limit on."""
    how = either(tuple(tool.describe for tool in answer.known if tool.name in running))
    message = f"CI runs {'; '.join(_not_enabled(name) for name in running)}; set {how}"
    return Result.failed(message, *(_turned_off(answer) or (f"set {how}",)))


def judge_limits(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass on a limit CI enforces; fail on one defined but not run, or on none."""
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known tool limits the length of {answer.language} functions",
        asks="whether CI limits function length",
        hint=_hint(answer),
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if answer.answer is Answer.YES:
        return _limited(answer)
    if running := answer.others():
        return _without_limits(answer, running)
    if files := answer.definitions():
        defining = tuple(name for name, _ in answer.defined)
        # Configured but not run (or run where it cannot fail): nothing in effect (docs/rules.md section 1).
        return Result.failed(
            f"{files_listed(files)} limits function length, but CI does not run {either(defining)}", _hint(answer)
        )
    return Result.failed("function length is never limited", *_turned_off(answer), _hint(answer))


__all__ = ["judge_limits"]
