"""Coverage policy: branch coverage (or the finest a known tool measures) is required, and a threshold that fails CI
enforces it, so it cannot decay unnoticed; path coverage is a bonus."""

from __future__ import annotations

from itertools import takewhile

from project_validator.core import Result
from project_validator.facts.coverage import Granularity, Rung
from project_validator.policy import lifted, unknown
from project_validator.questions import Answer
from project_validator.questions.coverage import CoverageAnswer, GranularityAnswer


def required_coverage(answer: CoverageAnswer) -> Granularity | None:
    """Branch coverage, or the finest a known tool measures below it; None when no tool measures the language."""
    possible = [found for found in answer.possible() if found.rank <= Granularity.BRANCH.rank]
    return possible[-1] if possible else None


def _missing(answer: CoverageAnswer, required: Granularity, *, allow_unknown: bool) -> Result:
    coarser = tuple(
        _reached(granularity, answer[granularity])
        for granularity in takewhile(lambda found: found is not required, answer.possible())  # coarsest first
        if answer[granularity].answer is Answer.YES
    )
    tools = answer[required].known
    known = f"consider measuring {required} coverage in CI" + (f": {', '.join(tools)}" if tools else "")
    if answer[required].answer is Answer.UNKNOWN and not allow_unknown:
        return unknown(f"whether CI measures {required} coverage", answer.unknowns, *coarser, known)
    enforced = _enforced_coarser(answer, required) is not None
    if coarser and enforced:  # docs/rules.md section 2: enforced, but coarser than required
        return Result.warned(
            f"coverage is enforced, but not {required} coverage", *coarser, known, cause="line-coverage"
        )
    if coarser:  # report-only (docs/rules.md section 1)
        return Result.failed(
            f"coverage is measured, but not {required} coverage, and no threshold fails CI",
            *coarser,
            known,
            cause="report-only",
        )
    return Result.failed(f"no {required} coverage measurement found in what CI runs", known)


def _enforced_coarser(answer: CoverageAnswer, required: Granularity) -> Granularity | None:
    """The finest granularity coarser than `required` that a threshold enforces, if any."""
    enforced = [
        granularity
        for granularity in answer.possible()
        if granularity.rank < required.rank and answer[granularity].rung is Rung.GATED
    ]
    return enforced[-1] if enforced else None


def _reached(granularity: Granularity, found: GranularityAnswer) -> str:
    """The highest rung reached, with its tools: `branch coverage is gated with gcovr`."""
    rung = found.rung or Rung.MEASURED
    return f"{granularity} coverage is {rung} with {', '.join(found.at(rung))}"


def _thresholds(found: GranularityAnswer) -> str:
    """How to gate: the thresholds of the tools that measure it here, else of every tool known for the language; a
    Codecov status target gates any (upstream #741)."""
    here = tuple(how for tool, how in found.gates if tool in found.tools)
    return ", ".join((*(here or (how for _tool, how in found.gates)), "a Codecov status target"))


def _next_rungs(granularity: Granularity, found: GranularityAnswer) -> tuple[str, ...]:
    """Hints for the rungs not yet reached: report, then gate."""
    rung = found.rung or Rung.MEASURED
    hints = {
        Rung.REPORTED: f"consider reporting {granularity} coverage where it can be seen (a report CI publishes, "
        "a coverage service)",
        Rung.GATED: f"fail CI when {granularity} coverage falls below a threshold ({_thresholds(found)})",
    }
    return tuple(hint for next_rung, hint in hints.items() if next_rung.rank > rung.rank)


def _ungated(answer: CoverageAnswer, required: Granularity) -> tuple[str, ...]:
    """Thresholds that gate nothing (`--fail-under=0`), when nothing else gates (upstream #477)."""
    if answer[required].rung is Rung.GATED:
        return ()
    return tuple(f"{tool}'s threshold fails no run ({why}): in place but not enforced" for tool, why in answer.ungated)


def _ungated_result(answer: CoverageAnswer, required: Granularity, message: str, hints: tuple[str, ...]) -> Result:
    """Coverage measured but not gated at `required`: a warning when a coarser threshold holds, else a failure."""
    coarser = _enforced_coarser(answer, required)
    if coarser is not None:  # enforced, but on lines: weaker than the bar
        return Result.warned(
            f"{message}; {coarser} coverage is enforced, but no {required} threshold", *hints, cause="line-coverage"
        )
    # report-only, like any gate that cannot fail CI (docs/rules.md section 1); a threshold that fails no run can't fail
    cause = "cant-fail" if answer.ungated else "report-only"
    return Result.failed(f"{message}, but no threshold fails CI when it falls", *hints, cause=cause)


def judge_coverage(answer: CoverageAnswer, *, allow_unknown: bool) -> Result:
    """Pass on required coverage a threshold enforces, with path coverage as a bonus; fail when nothing enforces it
    (report-only); skip a language no known tool measures."""
    required = required_coverage(answer)
    if required is None:
        return Result.skipped(f"no known tool measures the coverage of {answer.language}")
    if answer[required].answer is not Answer.YES:
        return _missing(answer, required, allow_unknown=allow_unknown)
    message = _reached(required, answer[required])
    if answer[required].rung is not Rung.GATED:
        hints = (*_next_rungs(required, answer[required]), *_ungated(answer, required))
        # A job or setting not read may hold the threshold (docs/rules.md section 1, rule 2).
        asks = f"{message}, but whether a {required} threshold fails CI"
        return lifted(
            _ungated_result(answer, required, message, hints), answer.unknowns, asks, allow_unknown=allow_unknown
        )
    path = answer[Granularity.PATH]
    if path.answer is Answer.YES:
        rung = path.rung or Rung.MEASURED
        bonus = f"{rung} with {', '.join(path.at(rung))}" + (" (not reported)" if rung is Rung.MEASURED else "")
        return Result.passed(f"{message}; path coverage bonus: {bonus}")
    if path.answer is Answer.IMPOSSIBLE:
        return Result.passed(message)
    return Result.passed(message, f"consider adding path coverage (e.g. {', '.join(path.known)})")


__all__ = ["judge_coverage", "required_coverage"]
