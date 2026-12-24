"""Static analysis and type checking policies: CI runs the required analyzers and a type checker; strict is a bonus."""

from __future__ import annotations

from project_validator.core import Result
from project_validator.facts.analysis import CHECKS, Strictness
from project_validator.policy import both, configured_idle, either, lifted, skipped_or_unknown, tools_ran
from project_validator.policy import files as files_listed
from project_validator.questions import Answer
from project_validator.questions.tooling import ToolAnswer


def _idle(answer: ToolAnswer, tools: tuple[str, ...]) -> list[str]:
    """Each of `tools`, which CI does not run, as configured or not, or run by the build on none of the targets."""
    where = "here" if answer.unit == "." else f"in {answer.unit}"
    return [
        f"the build runs {tool} on none of the targets compiling the {answer.language} files {where}"
        if tool in answer.unapplied
        else configured_idle(tool, files)
        if (files := answer.definitions((tool,)))
        else f"{tool} does not run"
        for tool in tools
    ]


def _analysis_hint(answer: ToolAnswer) -> str | None:
    """What to run: known analyzers other than those CI runs that cannot fail it; None when no other is left."""
    advised = [tool for tool, _ in answer.advised()]
    ways = answer.how(CHECKS, besides=advised)
    if not ways:
        return f"consider an analyzer that can fail CI beside {both(advised)}" if advised else None
    joined = both(ways) if any(tool.required for tool in answer.known) else either(ways)
    return f"consider running {joined} in CI"


def judge_analysis(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass when CI runs an analyzer and every required one, with checks defined where it has no defaults.

    Configured but not run fails; unknown is UNKNOWN unless `allow_unknown`.
    """
    hint = _analysis_hint(answer)
    hints = () if hint is None else (hint,)
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known static analyzer handles {answer.language}",
        asks="whether CI runs a static analyzer",
        hint=hint,
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if answer.answer is Answer.YES:
        undefined = answer.undefined()
        defaults = (f"{tool} has no configuration of its checks, so it runs only its defaults" for tool in undefined)
        problems = [*_idle(answer, answer.required_idle()), *defaults]
        if problems:
            rest = Result.warned(f"{tools_ran(answer)}, but {'; '.join(problems)}", *hints, cause="core-only")
            # What is not read may run the rest or define its checks (docs/rules.md section 1, rule 2).
            asks = f"{tools_ran(answer)}, but whether its rest is in place"
            return lifted(rest, answer.unknowns, asks, allow_unknown=allow_unknown)
        return Result.passed(tools_ran(answer))
    if idle := tuple(dict.fromkeys((*answer.unapplied, *(name for name, _ in answer.defined)))):
        return Result.failed("; ".join(_idle(answer, idle)), *hints)
    return Result.failed("no static analyzer runs", *hints)


def judge_type_checking(answer: ToolAnswer, *, allow_unknown: bool) -> Result:
    """Pass when CI runs a type checker; strict mode is a bonus; configured but not run fails."""
    hint = f"consider running a type checker in CI: {either(answer.how())}"  # the level asked: it runs
    settled = skipped_or_unknown(
        answer.answer,
        answer.unknowns,
        impossible=f"no known type checker handles {answer.language}",
        asks="whether CI runs a type checker",
        hint=hint,
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    if answer.answer is Answer.YES:
        if strict := answer.providing(Strictness.STRICT):
            where = (f"{tool} ({files_listed(read)})" if (read := answer.read_by(tool)) else tool for tool in strict)
            return Result.passed(f"{tools_ran(answer)}; strict mode bonus: {', '.join(where)}")
        return Result.passed(
            tools_ran(answer), f"consider enabling strict mode: {either(answer.how(Strictness.STRICT))}"
        )
    if configured := [name for name, _ in answer.defined]:
        return Result.failed("; ".join(_idle(answer, tuple(configured))), hint)
    return Result.failed("no type checker runs", hint)


__all__ = ["judge_analysis", "judge_type_checking"]
