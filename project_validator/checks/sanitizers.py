"""Sanitizers are used in some configuration: ASan and UBSan for C and C++, and TSan in units with threads (any one
warns, none fails), Miri or `-Zsanitizer` for Rust, `go test -race` for Go. `ci-build-types` asks for builds with and
without them."""

from __future__ import annotations

from dataclasses import replace

from project_validator.c_family.sanitizers import FUZZED, TSAN, TSAN_HINT
from project_validator.core import Result, Status, merged, relined, scaled
from project_validator.facts.practices import PracticeName, handled
from project_validator.judging import answered_check
from project_validator.policy import lifted, unknown
from project_validator.policy.practices import judge_settings
from project_validator.questions.sanitizers import PlatformCode, SanitizerAnswer, sanitizer_answers, sanitizer_names
from project_validator.words import together


def _beside(result: Result, found: Result, share: float) -> Result:
    """`result` with what is `found` of code only some platforms build said after it, at the worse status, with the
    notes of both. Worse, `found` judges only that code's `share` of the lines; the rest keep `result`'s (#694)."""
    notes = (*result.notes, *found.notes)
    if found.status.severity <= result.status.severity:
        return replace(result.with_details(found.message, *found.details), notes=notes)
    message = f"{result.message}; {found.message}"
    lines = merged(scaled(result.histogram, 1.0 - share), scaled(found.histogram, share))
    judged = replace(found, details=(*result.details, *found.details), notes=notes)
    return relined(judged, lines, status=found.status, message=message, causes=found.causes)


def _platform_code(code: PlatformCode, *, allow_unknown: bool) -> Result:
    """Code only some platforms build whose toolchains run a sanitizer: missed where no CI job on its platforms runs
    one, warned of a sanitizer its toolchains support that none runs (#694)."""
    if not code.reached:
        missed = Result.failed(
            f"{code.shown}: no sanitizer run reaches it", f"run a sanitizer in a CI job on {code.where}"
        )
        unknowns = ("a CI job on an OS not known runs sanitizers",) if code.unknown else ()
        asks = f"whether a sanitizer run reaches the {code.shown}"
        return lifted(missed, unknowns, asks, allow_unknown=allow_unknown)
    if code.missing:
        ran = together(sanitizer_names(code.ran & code.supported))
        missing = together(sanitizer_names(code.missing))
        return Result.warned(
            f"{code.shown} runs {ran} alone: {missing} missing",
            f"run {missing} in a CI job on {code.where}",
            cause="core-only",
        )
    return Result.passed(code.shown)


def _judge(answer: SanitizerAnswer, *, allow_unknown: bool) -> Result:
    """The settings policy, warning when only fuzz targets run under the sanitizers: only what they reach is checked,
    not the tests (docs/rules.md section 2). Where ThreadSanitizer is missing, says it needs a build of its own. Code
    only some platforms build is judged after (`_platform_code`)."""
    result = _shared(answer, allow_unknown=allow_unknown)
    for code in answer.platform_code:
        if code.unrun and not allow_unknown:
            unrun = (f"no CI job runs on {code.where}, so the sanitizers its toolchain supports are not known",)
            asked = unknown(f"whether a sanitizer run reaches the {code.shown}", unrun)
            result = _beside(result, asked, code.share)
        elif code.unrun:
            result = result.noted(f"{code.shown}: no CI job runs on them, so it is skipped")
        elif not code.supported:
            result = result.noted(f"{code.shown}: no sanitizer runs on its toolchain, so it is skipped")
        elif (found := _platform_code(code, allow_unknown=allow_unknown)).message != code.shown:
            result = _beside(result, found, code.share)
    return result


def _shared(answer: SanitizerAnswer, *, allow_unknown: bool) -> Result:
    result = judge_settings(answer, allow_unknown=allow_unknown)
    if any(TSAN.name in compiled.missing for compiled in answer.compiled) and result.status is not Status.PASS:
        result = result.with_details(TSAN_HINT)
    shown = answer.shown()
    if result.status is Status.PASS and shown and all(found.endswith(FUZZED) for found in shown):
        runners = " and ".join(dict.fromkeys(shown))
        fuzzed = Result.warned(
            f"sanitizers run only in the {runners}: only what they reach is checked",
            "run the tests under -fsanitize=address,undefined too",
            cause="fuzz-only-sanitizer",
        )
        # What is not read may run the tests under them too (docs/rules.md section 1, rule 2).
        asks = f"whether sanitizers run beyond the {runners}"
        return lifted(fuzzed, answer.unknowns, asks, allow_unknown=allow_unknown)
    return result


sanitizers = answered_check(
    name=PracticeName.SANITIZERS,
    description="Sanitizers are used in some configuration: AddressSanitizer and UndefinedBehaviorSanitizer for "
    "C and C++, and ThreadSanitizer where the build files show threads (any one alone warns), cargo miri test or "
    "-Zsanitizer for Rust, go test -race for Go",
    languages=handled(PracticeName.SANITIZERS),
    answers=sanitizer_answers,
    judge=_judge,
)
