"""Settings policies: every strict warning is on for each compiler CI uses, and warnings fail at least one build.

Messages follow the practice's `Wording`: what the settings are called, how to set them, and profile overrides.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from project_validator import policy_tables
from project_validator.core import Result, reworded
from project_validator.policy import both, configured_idle, either, files, unknown
from project_validator.questions import Answer
from project_validator.questions.practices import Compiled, PracticeAnswer


def _described(
    compiled: tuple[Compiled, ...], names: Callable[[Compiled], tuple[str, ...]], joined: Callable[[Iterable[str]], str]
) -> str:
    """The `names` per compiler, joined; compilers with the same names are grouped, and none named if all agree."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for compiled_for in compiled:
        if found := names(compiled_for):
            groups.setdefault(found, []).append(compiled_for.compiler or "")
    if len(groups) == 1 and len(next(iter(groups.values()))) == len(compiled):
        return joined(next(iter(groups)))
    return "; ".join(f"{joined(found)} for {' and '.join(compilers)}" for found, compilers in groups.items())


def _found(compiled: Compiled) -> tuple[str, ...]:
    return tuple(name for name, _ in compiled.found)


def _shown(compiled: Compiled) -> tuple[str, ...]:
    """What met each requirement as the evidence shows it (valgrind memcheck), else its name."""
    shown = dict(compiled.shown)
    return tuple(shown.get(name, name) for name, _ in compiled.found)


def _missing(compiled: Compiled) -> tuple[str, ...]:
    return compiled.missing


def _why(answer: PracticeAnswer) -> tuple[str, ...]:
    """What meets a requirement elsewhere but does not reach here, where each requirement is missing, each tool
    that would meet one that is configured but not run, and what is set behind build options no CI build sets."""
    lacking = (_lacked(name, places, lowered=name in answer.lowered) for name, places in answer.lacking)
    idle = (configured_idle(tool, paths) for tool, paths in answer.idle)
    return (*_unreached(answer), *lacking, *idle, *_switched_off(answer))


def _switched_off(answer: PracticeAnswer) -> tuple[str, ...]:
    """`-Werror is set in CMakeLists.txt only with -DWERROR=ON, which no CI build is configured with` (upstream
    #772)."""
    return tuple(
        f"{name} is set in {where} only with {' '.join(definitions)}, which no CI build is configured with"
        for name, where, definitions in answer.switched_off
    )


def _unreached(answer: PracticeAnswer) -> tuple[str, ...]:
    """`eslint is found but reaches none of the TypeScript files here`: CI runs it, or a build sets it, elsewhere."""
    where = "here" if answer.unit == "." else f"in {answer.unit}"
    return tuple(
        f"{name} is found but reaches none of the {answer.language} files {where}" for name in answer.unreached
    )


def _lacked(name: str, places: tuple[str, ...], *, lowered: bool) -> str:
    """`name: missing in a.pm` (`lowered in build.gradle.kts`, #965), about that file when there is only one."""
    said = f"{name}: {'lowered' if lowered else 'missing'} in {files(places)}"
    return reworded(said, places[0]) if len(places) == 1 else said


# Each language's core of `compiler-warnings` (docs/rules.md section 2, #868).
CORES: dict[str, tuple[str, ...]] = {
    language: tuple(names) for language, names in policy_tables.load("warning_cores")["cores"].items()
}


def _core_missing(language: str, compiled: Compiled) -> tuple[str, ...]:
    """The core (`CORES`) `compiled`'s compiler asks for and lacks. A language asking one setting has no row: found
    nothing, it fails before."""
    return tuple(name for name in CORES.get(language, ()) if name in compiled.missing)


def _required(answer: PracticeAnswer) -> dict[str, None]:
    return dict.fromkeys(name for compiled in answer.compiled for name in compiled.missing)


def judge_warnings(answer: PracticeAnswer, *, allow_unknown: bool) -> Result:
    """Pass when every setting is on; warn, naming the missing, when some are; fail when none are."""
    words = answer.practice.words
    joined = words.separator.join
    if answer.answer is Answer.YES:
        return Result.passed(f"strict {words.kind} are enabled: {_described(answer.compiled, _found, joined)}").noted(
            *answer.notes
        )
    hint = words.hint or f"enable {joined(_required(answer))}"
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown(f"whether the strict {words.kind} are enabled", answer.unknowns, hint)
    if not answer.found() and answer.unreached:
        where = "here" if answer.unit == "." else f"in {answer.unit}"
        return Result.failed(f"no {words.kind} reach the {answer.language} files {where}", hint, *_why(answer))
    if not answer.found():
        return Result.failed(f"no {words.kind} found; enable at least {joined(_required(answer))}", hint, *_why(answer))
    missing = _described(answer.compiled, _missing, ", ".join)
    found = f"found {_described(answer.compiled, _found, joined)}"
    details = (found, f"enable {missing}", *_why(answer))
    # Without the core: FAIL; core but not the rest: WARN (docs/rules.md section 2, #868).
    if core := _described(answer.compiled, lambda each: _core_missing(answer.language, each), joined):
        failed = Result.failed(f"the core of the {words.kind} is missing: {core}", *details, cause="no-core")
        return failed.noted(*answer.notes)
    return Result.warned(f"missing {words.kind}: {missing}", *details, cause="core-only").noted(*answer.notes)


def judge_settings(answer: PracticeAnswer, *, allow_unknown: bool) -> Result:
    """The hardening and sanitizers policies: all settings on passes, some warns, none fails.

    A practice that forbids settings passes when none is found.
    """
    practice, words = answer.practice, answer.practice.words
    joined = words.separator.join
    if answer.skipped is not None:
        return Result.skipped(answer.skipped)
    # With unknowns allowed, a forbidding practice is met when none of its settings was found.
    nothing_forbidden = practice.forbids and answer.answer is Answer.UNKNOWN and allow_unknown and not answer.found()
    if answer.answer is Answer.YES or nothing_forbidden:
        found = _described(answer.compiled, _found, joined)
        return Result.passed(words.passed.format(found=found) if words.passed else f"{words.kind} are enabled: {found}")
    hint = words.hint
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        asked = f"whether {words.kind} are kept" if practice.forbids else f"whether the {words.kind} are enabled"
        return unknown(asked, answer.unknowns, hint)
    if practice.forbids:
        return Result.failed(f"{words.failed}: {joined(answer.found())}", hint)
    if not answer.found():
        failed = words.failed or f"no {words.kind} found; enable {joined(_required(answer))}"
        return Result.failed(failed, hint, *_why(answer))
    missing = _described(answer.compiled, _missing, ", ".join)
    found = f"found {_described(answer.compiled, _shown, joined)}"
    return Result.warned(
        f"missing {words.kind}: {missing}", found, f"enable {missing}", *_why(answer), cause="core-only"
    )


def judge_any_one(answer: PracticeAnswer, *, allow_unknown: bool) -> Result:
    """Pass when any configuration meets the setting (advising the preferred one); else fail."""
    words = answer.practice.words
    found = ", ".join(answer.shown())
    if answer.skipped is not None:
        return Result.skipped(answer.skipped)
    if answer.answer is Answer.YES:
        passed = (words.passed or "warnings are treated as errors with {found}").format(found=found)
        preferred_met = not words.preferred or set(words.preferred) & set(answer.found())
        return Result.passed(passed, *(() if preferred_met else (words.preference,)))
    hint = words.hint or f"enable {either(_required(answer))}"
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown(words.question or "whether warnings are treated as errors", answer.unknowns, hint)
    missed = Result.failed  # the ladder: nothing in effect fails
    if answer.core_found:  # the core, not the rest (docs/rules.md section 2; #907)
        message = f"only the core of {words.kind}: errors fail CI with {both(answer.core_found)}, not every warning"
        return Result.warned(message, hint, cause="core-only")
    if answer.parts_found:
        found, missing = both(answer.parts_found), both(answer.parts_missing)
        verb = "is" if len(answer.parts_found) == 1 else "are"
        message = f"warnings are only partly treated as errors: {found} {verb} set, not {missing}"
        return Result.warned(message, hint, cause="core-only")
    failed = words.failed or f"warnings are not treated as errors in {words.searched}"
    return missed(failed, *_unreached(answer), hint, *_switched_off(answer))


judge_hardening = judge_settings

__all__ = ["judge_any_one", "judge_hardening", "judge_settings", "judge_warnings"]
