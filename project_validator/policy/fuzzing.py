"""Fuzz-testing policy: the project has fuzz targets and CI runs them (the core), from a corpus kept between runs or
continuously (the rest; docs/rules.md section 2, #557)."""

from __future__ import annotations

from project_validator.core import Result, Status
from project_validator.policy import both, either, files, unknown
from project_validator.questions import Answer
from project_validator.questions.fuzzing import FuzzAnswer
from project_validator.words import counted


def _no_targets(answer: FuzzAnswer) -> Result:
    """The failure with no fuzz target, the core not met (docs/rules.md section 2; #886): a fuzzer CI runs without
    targets, property-based tests alone, or nothing. Targets that may exist unread are UNKNOWN before this."""
    hint = f"consider adding {either(answer.tools.how())}"  # asked at RUNS
    kinds = dict.fromkeys(kind for tool in answer.tools.known for kind in (tool.kinds or (tool.describe,)) if kind)
    ran = (*answer.tools.providing(), *answer.other_runs)
    if ran:
        return Result.failed(
            f"CI runs {both(ran)}, but no fuzz targets were recognised ({either(kinds)})",
            f"consider adding a fuzz target ({either(kinds)})",
        )
    if answer.property_files:
        return Result.failed(f"only property-based tests ({files(answer.property_files)}); no fuzz targets", hint)
    return Result.failed(f"no fuzz targets found ({either(kinds)})" if kinds else "no fuzz targets found", hint)


def judge_fuzzing(answer: FuzzAnswer, *, allow_unknown: bool) -> Result:
    """Pass when fuzz targets exist and CI runs them; targets CI never runs, or none, fail."""
    tools = answer.tools
    if tools.answer is Answer.IMPOSSIBLE:
        return Result.skipped(f"no known fuzzer runs {answer.language}")
    targets = tools.definitions()
    if not targets and tools.unknown_definitions and not allow_unknown:
        return unknown("whether there are fuzz targets", tools.unknown_definitions)
    if not targets:
        return _no_targets(answer)
    found = f"fuzz targets in {counted(len(targets), 'file')}"
    if answer.answer is Answer.YES:
        return _rest(answer, f"{found}, run by {both((*tools.providing(), *answer.other_runs))}", allow_unknown)
    fuzzers = either(tools.how())
    run = f"run {fuzzers} in CI"
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown("whether CI runs the fuzz targets", tools.unknowns, run)
    return Result.failed(f"{found}, but no CI configuration runs {fuzzers}", run)


def judge_fuzzing_runs(answer: FuzzAnswer, *, allow_unknown: bool) -> Result:
    """`judge_fuzzing`, naming the fuzzing steps whose language is not read when no fuzz target is found, where a
    fuzzer could run (not SKIP): they find none either (#890)."""
    result = judge_fuzzing(answer, allow_unknown=allow_unknown)
    if answer.tools.definitions() or result.status is Status.SKIP:
        return result
    return result.with_details(*answer.unread_runs)


KEEP = (
    "commit a seed corpus the runs are given, restore the corpus between runs (actions/cache), or fuzz "
    "continuously (ClusterFuzzLite batch mode, OSS-Fuzz)"
)


def _rest(answer: FuzzAnswer, found: str, allow_unknown: bool) -> Result:
    """With the core met: pass when a corpus is kept or fuzzing is continuous, else warn (the corpus starts empty)."""
    kept = answer.corpus
    times = tuple(f"fuzzing time of {time}" for time in kept.times)
    if kept.kept:
        return Result.passed(found, *(f"corpus: {entry}" for entry in kept.kept), *times)
    if kept.unknowns and not allow_unknown:
        return unknown("whether the fuzz corpus is kept", kept.unknowns, KEEP, because="it is outside the repository")
    return Result.warned(f"{found}, but the corpus starts empty on each run", KEEP, *times, cause="core-only")


__all__ = ["KEEP", "judge_fuzzing", "judge_fuzzing_runs"]
