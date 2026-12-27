"""Checks built from a question and its policy, judged per language and unit.

Results are labelled by language, unit or both, as far as they differ. `combined` folds several into one: skips drop
out unless all skip, agreeing results are said once, otherwise each is labelled and the worst status wins.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import PurePosixPath
from typing import TypedDict

from project_validator import policy_tables
from project_validator.breaches import breached, breaching_files
from project_validator.components import component_cache
from project_validator.core import (
    Check,
    Context,
    Detail,
    Histogram,
    Placed,
    Result,
    Status,
    adding,
    lost,
    merged,
    relined,
    reworded,
    scaled,
)
from project_validator.ecosystems import Ecosystem, ecosystems_for, registered
from project_validator.facts import Facts
from project_validator.facts.auxiliary import auxiliary_label, by_role, implied
from project_validator.facts.exit_status import BY_HAND
from project_validator.facts.roles import AUXILIARY_UNITS
from project_validator.facts.structure import SourceFile, Unit, host_built
from project_validator.facts.tools import AFTER_MERGE, ON_LABEL, WEAKER, WEAKER_CAUSES, by_settings, handling
from project_validator.policy import UNREAD, Judge, both, files, lifted, unknown
from project_validator.questions import AdvisedTools, InertTools, LanguageAnswers, RanTools, UnitAnswer, UnreadSettings
from project_validator.questions.compiled import uncompiled
from project_validator.questions.reach import Reach, product_files, skipped_files, skipped_kind, skipped_why
from project_validator.words import counted, folder, together


def labelled(results: Mapping[str, Result], weights: Mapping[str, float] | None = None) -> Result:
    """One result for several labelled subjects: the worst status wins, and each subject keeps its lines (upstream
    #877), as the mean of their histograms by `weights` (each subject's lines; the same when not given or all 0)."""
    status = max((result.status for result in results.values()), key=lambda status: status.severity)
    shares = _shares(tuple(results), weights or {})
    # A message holds for each label (`Elixir and Elixir (tests only): 1 build output is committed`); an item, a
    # detail or a note, is one, named once (#786).
    messages = _joined((label, result.message) for label, result in results.items())
    details = _joined(((label, detail) for label, result in results.items() for detail in result.details), item=True)
    notes = _joined(((label, note) for label, result in results.items() for note in result.notes), item=True)
    return Result(
        status=status,
        message="; ".join(_prefixed(label, message) for label, message in messages),
        details=tuple(reworded(_prefixed(label, detail), detail) for label, detail in details),
        notes=tuple(reworded(_prefixed(label, note), note) for label, note in notes),
        **_folded(status, tuple((shares[label], result) for label, result in results.items())),
    )


def _joined[T: str](items: Iterable[tuple[str, T]], *, item: bool = False) -> list[tuple[str, T]]:
    """Each text once, under the labels of every subject giving it, where it first comes: a result names each item
    once, with every language it concerns (docs/rules.md, G5, #786). An item is its text at its file and line."""
    groups: dict[tuple[str, str | None, int | None], tuple[list[str], T]] = {}
    for label, text in items:
        place = (text.file, text.line) if isinstance(text, Detail) else (None, None)
        groups.setdefault((str(text), *place), ([], text))[0].append(label)
    return [(_together(labels, item=item), text) for labels, text in groups.values()]


def _together(labels: list[str], *, item: bool) -> str:
    """The labels in one, by language (#738), one language's places in their order (the root first); an `item` of
    `Elixir` and `Elixir (tests only)` is Elixir's (#786)."""
    kept = [label for label in labels if not (item and re.sub(r" \(.*", "", label) in set(labels) - {label})]
    return together(sorted(kept, key=lambda label: re.split(r" in | \(", label)[0]))


def _prefixed(label: str, text: str) -> str:
    """`text` under `label`, unless its own places carry the label, or one of the names it joins, already
    (`CMake (tests only): ...`, #714; `Elixir: ...` under `Elixir and Erlang`, #738)."""
    names = (label, *re.split(r", | and ", label))
    carried = tuple(f"{name}{mark}" for name in names for mark in (": ", " (", " and ", ", "))
    return text if text.startswith(carried) else f"{label}: {text}"


# The least share a language or unit weighs, in results as in the score (policy/score.toml `[weights]`).
FLOOR: float = policy_tables.load("score")["weights"]["floor"]


def _shares(labels: tuple[str, ...], weights: Mapping[str, float]) -> dict[str, float]:
    """Each label's share of the lines `weights` gives every label, at least `FLOOR` before they are made to add up,
    as the score weighs sizes (docs/score.md): a label with no lines (a tool's settings file) still decides lines of
    its own (#959). The same for each when none or all weigh 0."""
    total = sum(weights.values())
    if not total:
        return dict.fromkeys(labels, 1.0 / len(labels))
    floored = {label: max(FLOOR, weights[label] / total) for label in labels}
    return {label: share / sum(floored.values()) for label, share in floored.items()}


class _Lines(TypedDict, total=False):
    share: float
    lines: Histogram
    floor: float
    causes: tuple[str, ...]


def _folded(status: Status, results: tuple[tuple[float, Result], ...]) -> _Lines:
    """The lines of `status` folded from the `results`, each weighed by its share (#930, #937): a warning or failure
    keeps each subject's lines under their own causes; an unknown keeps what they fill, as lines that pass. Its causes
    are the first of its worst subjects'."""
    worst = [result for _, result in results if result.status is status]
    causes = worst[0].causes
    if status in (Status.WARN, Status.FAIL):
        return {"lines": merged(*(scaled(result.histogram, part) for part, result in results)), "causes": causes}
    if status is Status.UNKNOWN:
        return {"floor": sum(part * result.fill for part, result in results), "causes": causes}
    # Passing, it reaches as far as its subjects do (skipped, it judges no line whatever its share).
    return {"share": sum(part * result.share for part, result in results)}


def combined[K](
    results: Mapping[K, Result],
    *,
    label: Callable[[K, tuple[K, ...]], str],
    none: str,
    weights: Mapping[K, float] | None = None,
    always: bool = False,
) -> Result:
    """One result for several subjects (see the module docstring); skipped with `none` when there are none.

    `label` gets each subject and all kept subjects, to name it as far as it differs, or `always` (#738); `weights`,
    each subject's lines (see `labelled`).
    """
    if not results:
        return Result.skipped(none)
    if judged_ := {key: result for key, result in results.items() if result.status is not Status.SKIP}:
        results = judged_
    # Lines are no part of a result's equality (`Result.lines`): results the same but for them are not one.
    if not always and len({(result, result.histogram) for result in results.values()}) == 1:
        return next(iter(results.values()))
    kept = tuple(results)
    named = {key: label(key, kept) for key in results}
    return labelled(
        {named[key]: result for key, result in results.items()},
        {named[key]: weight for key, weight in (weights or {}).items() if key in named},
    )


def _auxiliary_only(result: Result) -> tuple[str, ...]:
    """The `--auxiliary` names when every place of the result is auxiliary code; else empty."""
    if not result.places or not all(place.auxiliary for place in result.places):
        return ()
    return tuple(sorted({name for place in result.places for name in place.auxiliary}))


def _ecosystem_label(ecosystem: Ecosystem, result: Result) -> str:
    return _named(ecosystem.label, _auxiliary_only(result))


# What a companion ecosystem's places are named as auxiliary code (`documentation only`).
_COMPANION = implied("docs")


def _companions(folded: Result, results: Mapping[Ecosystem, Result], facts: Facts) -> Result:
    """`folded` with a companion ecosystem's (a docs site's) places auxiliary when a product language is judged: its
    FAIL is a FAIL at half weight (docs/rules.md section 3)."""
    if not _product_judged(results, facts):
        return folded
    labels = {ecosystem.label for ecosystem in results if ecosystem.companion is not None}
    places = tuple(
        replace(place, auxiliary=place.auxiliary or (_COMPANION,)) if place.ecosystem in labels else place
        for place in folded.places
    )
    return replace(folded, places=places)


def _product_judged(results: Mapping[Ecosystem, Result], facts: Facts) -> bool:
    """Whether a language with code outside the companion ecosystems' (the docs site's) is judged."""
    companions = [ecosystem.companion for ecosystem in results if ecosystem.companion is not None]
    products = {
        source.language
        for source in facts.of(SourceFile)
        if source.language and not any(pattern.search(source.path) for pattern in companions)
    }
    return any(
        ecosystem.kind == "language" and ecosystem.languages & products and result.status is not Status.SKIP
        for ecosystem, result in results.items()
    )


def by_ecosystem(
    results: Mapping[Ecosystem, Result], asked: Mapping[Ecosystem, frozenset[str]] | None = None
) -> Result:
    """One result for several ecosystems, labelled where they differ; auxiliary-only results are always labelled.

    Given the languages each ecosystem is `asked` of, in a project of more than one language, the result is always
    labelled, by those languages (docs/rules.md, G5, #738)."""
    always = asked is not None

    def label(ecosystem: Ecosystem, _: tuple[Ecosystem, ...]) -> str:
        if asked is None:
            return _ecosystem_label(ecosystem, results[ecosystem])
        named = together(sorted(asked.get(ecosystem, frozenset()))) or ecosystem.label
        return _named(named, _auxiliary_only(results[ecosystem]))

    folded = combined(results, label=label, none="no recognised ecosystem in the project", always=always)
    judged_ = [ecosystem for ecosystem, result in results.items() if result.status is not Status.SKIP]
    if len(judged_) == 1 and _auxiliary_only(results[judged_[0]]) and folded.status is not Status.SKIP:
        folded = labelled({_ecosystem_label(judged_[0], results[judged_[0]]): folded})
    places = tuple(
        found
        for ecosystem, result in results.items()
        for found in (
            tuple(replace(place, ecosystem=ecosystem.label) for place in result.places)
            or (Placed(ecosystem=ecosystem.label, unit="", result=result),)
        )
    )
    return replace(folded, places=places)


def check_each_ecosystem[Rules](
    context: Context,
    rules: Mapping[Ecosystem, Rules],
    judge: Callable[[Rules, Context], Result],
    asks: Callable[[Ecosystem, Rules], frozenset[str]] = lambda ecosystem, _: ecosystem.languages,
) -> Result:
    """Judge each ecosystem the project uses by its rules; the worst result wins (see `_companions`). In a project of
    several languages, the result names those `asks` gives (docs/rules.md, G5, #738)."""
    used = ecosystems_for(context.structure.languages_and_formats, rules)
    results = {ecosystem: judge(rules[ecosystem], context) for ecosystem in used}
    languages = context.structure.languages
    asked = {ecosystem: asks(ecosystem, rules[ecosystem]) & languages for ecosystem in used}
    return _companions(by_ecosystem(results, asked if len(languages) > 1 else None), results, context.facts)


# The checks auxiliary code is asked (`policy/score.toml`); for every other check it is neither judged nor scored.
FOR_AUXILIARY = frozenset(policy_tables.load("score")["tiers"]["auxiliary"]["checks"])
# The checks an ecosystem's own code shows as SKIP (`policy/score.toml` `[tiers.auxiliary]`).
SHOWN_SKIPPED = frozenset(policy_tables.load("score")["tiers"]["auxiliary"]["skipped"])


class _NotForAuxiliary:
    """The checks auxiliary code is not asked: all but `FOR_AUXILIARY`."""

    def __contains__(self, name: object) -> bool:
        return name not in FOR_AUXILIARY


NOT_FOR_AUXILIARY = _NotForAuxiliary()

# Native-build checks, skipped for C/C++ compiled by another ecosystem's build, which is judged as that ecosystem's
# (upstream #186).
OF_A_NATIVE_BUILD = frozenset(
    {
        "ci-build-types",
        "compiler-extensions",
        "out-of-source-build",
        "compile-commands",
        "top-level-guard",
        "vcs-ignore",
        "platform-matrix",
    }
)

# (language, unit, the --auxiliary names of its code: empty for product code). A unit's language may have two: its
# product code and the named code beside it (#714).
type _Place = tuple[str, str, tuple[str, ...]]
type _About = Mapping[_Place, tuple[str, ...]]  # the names selecting a place's files (see `product_files`)
# Each answer with its --auxiliary names (empty: product), and the names selecting its files.
type _Found[A] = list[tuple[A, tuple[str, ...], tuple[str, ...]]]


def _label(place: _Place, places: tuple[_Place, ...]) -> str:
    """A result's label: language, unit or both, as far as they differ, plus any auxiliary names."""
    language, unit, named = place
    languages, units = {found[0] for found in places}, {found[1] for found in places}
    where = folder(unit, slash=False)  # pragma: no mutate (slash=None reads as False)
    name = language if len(units) == 1 else where if len(languages) == 1 else f"{language} in {where}"
    return _named(name, named)


def _with_names(auxiliary: tuple[str, ...]) -> Callable[[str, tuple[str, ...]], str]:
    """A label for each language of a place, with the place's auxiliary names (see `combined`)."""
    return lambda language, _: _named(language, auxiliary)


def _named(name: str, auxiliary: tuple[str, ...] | None) -> str:
    """`Python (tests only)`: a name with its auxiliary label, if any."""
    return f"{name} ({auxiliary_label(auxiliary)})" if auxiliary else name


def auxiliary_unit_roles(facts: Facts) -> dict[str, str]:
    """Auxiliary units (tests, examples, docs, ...) -> role, only when a product unit has code of its own."""
    units = facts.of(Unit)
    if not any(unit.role == "product" and (unit.languages or unit.formats) for unit in units):
        return {}
    return {unit.directory: unit.role for unit in units if unit.role in AUXILIARY_UNITS}


# A result whose gate is in effect: a pass, or a warning short of the bar.
_IN_EFFECT = (Status.PASS, Status.WARN)
# The cause of code only runs after merge reach (`policy/causes.toml`).
AFTER_MERGE_CAUSE = "after-merge"


# `check` is only compared with the checks a schedule counts for: no other name changes what it does.
def not_enforced(result: Result, answer: object, check: str = "") -> Result:  # pragma: no mutate
    """Add to a non-passing result the tools CI runs that cannot fail it, and those that check nothing.

    Advisory tools (`continue-on-error`, `allow_failure`) leave a failure a failure, under the cause `cant-fail`; a
    run only after merge, on a label or weaker warns (the ladder, docs/rules.md section 1). Inert commands (`ruff check
    --version`, upstream #476) earn nothing.
    """
    if result.status is Status.PASS:
        return result
    if isinstance(answer, InertTools) and (inert := answer.inert_tools()):
        result = _with_inert(result, inert)
    if not isinstance(answer, AdvisedTools) or not (advised := answer.advised()):
        return result
    details = tuple(reworded(_advised(tool, why), why) for tool, why in advised)
    if result.status is not Status.FAIL:
        return result.with_details(*details)
    return _out_of_reach(_failed_advised(result, advised, details, check), answer, advised)


def _out_of_reach(result: Result, answer: object, advised: tuple[tuple[str, str], ...]) -> Result:
    """A failure for runs that cannot fail CI names the code they do not reach as well, as one for runs that can
    (upstream #760). Runs that reach none of it are said to run on none of it."""
    found = getattr(answer, "advisory_reach", None)
    if result.status is not Status.FAIL or not isinstance(found, Reach) or not found.missed:
        return result
    if found.share <= 0:
        tools = ", ".join(dict.fromkeys(tool for tool, _ in advised))
        result = replace(result, message=f"{tools} runs, but on none of this code")
    reach_it = f"make its runs reach {', '.join(place for place, _ in found.missed)} too"
    # A tool answer, the one kind with a reach, has a language: the default is never taken.
    language = getattr(answer, "language", "")  # pragma: no mutate
    return result.with_details(*_said(found.missed, (), found.lines, language), reach_it)


def _with_inert(result: Result, inert: tuple[tuple[str, str], ...]) -> Result:
    """The result with the inert tools said; its message says so when their own settings leave them nothing."""
    result = result.with_details(*(reworded(_INERT.format(tool=tool, why=why), why) for tool, why in inert))
    if settled := tuple(dict.fromkeys(tool for tool, why in inert if by_settings(why))):
        result = replace(result, message=_SETTLED.format(tools=" and ".join(settled)))
    return result


def _failed_advised(
    result: Result, advised: tuple[tuple[str, str], ...], details: tuple[str, ...], check: str
) -> Result:
    """A failure whose tools run but cannot fail CI, placed on the ladder."""
    # The ladder: a run that cannot fail is nothing in effect, so the result stays a failure; a run only after merge
    # is in effect but late, so it warns (docs/rules.md section 5), and fully counts where a schedule is accepted.
    if all(why.startswith(WEAKER) for _, why in advised):
        return _weaker(result, advised, details)
    if all(why.startswith(AFTER_MERGE) for _, why in advised):
        return _after_merge(result, advised, details, check)
    if all(why.startswith((AFTER_MERGE, ON_LABEL)) for _, why in advised):
        return _labelled(result, advised, details)
    # Detected but not automated: say what runs and why it cannot gate, not that nothing was found. Run by hand or
    # from local automation, it is on the by-hand rung; otherwise its exit status cannot fail CI.
    tool, why = advised[0]
    cause = "by-hand" if why.startswith((BY_HAND, *_LOCAL_ONLY)) else "cant-fail"
    more = len(dict.fromkeys(name for name, _ in advised)) - 1
    said = why.removeprefix("it ") if why.startswith("it ") else f"cannot fail CI ({why})"
    message = f"{tool} {said}" + (f" (and {more} more run{'s' * (more > 1)} that cannot gate)" if more > 0 else "")
    return replace(result, message=message, causes=(cause,)).with_details(*details, *_automate(why))


def _weaker(result: Result, advised: tuple[tuple[str, str], ...], details: tuple[str, ...]) -> Result:
    """In effect, but weaker (an unmaintained tool, a run that corrects what it can): it warns, on the first's row."""
    tools = ", ".join(dict.fromkeys(tool for tool, _ in advised))
    weaker = "; ".join(dict.fromkeys(why.removeprefix("it ") for _, why in advised))
    why = advised[0][1]
    cause = next(row for weaker, row in WEAKER_CAUSES.items() if why.startswith(weaker))
    return replace(result, status=Status.WARN, message=f"{tools} runs, but {weaker}", causes=(cause,)).with_details(
        *details
    )


def _labelled(result: Result, advised: tuple[tuple[str, str], ...], details: tuple[str, ...]) -> Result:
    """A label a person adds runs it before merge, but only on the pull requests someone labels: short of the bar."""
    tool, why = next((tool, why) for tool, why in advised if why.startswith(ON_LABEL))
    message = f"{tool} {why.removeprefix('it ')}, so it warns: a change nobody labels is not checked"
    return replace(result, status=Status.WARN, message=message, causes=("labelled-pr",)).with_details(
        *details, *_automate(why)
    )


def _after_merge(result: Result, advised: tuple[tuple[str, str], ...], details: tuple[str, ...], check: str) -> Result:
    """A failure whose tools run only after merge: a pass where a schedule is accepted, else a warning."""
    tools = ", ".join(dict.fromkeys(tool for tool, _ in advised))
    if check in SCHEDULE_ACCEPTED:
        return Result.passed(f"{tools} runs after merge, which counts for this check", *details)
    message = f"{tools} runs only after merge"
    return replace(result, status=Status.WARN, message=message, causes=(AFTER_MERGE_CAUSE,)).with_details(*details)


def _advised(tool: str, why: str) -> str:
    """The detail for a run that cannot gate: local automation says where it runs, not that CI runs it."""
    if why.startswith(_LOCAL):
        return f"{tool} {why.removeprefix('it ')}"
    if why.startswith(WEAKER):  # it can fail CI, only less than it should
        return f"{tool} runs in CI, but {why.removeprefix('it ')}"
    return _ADVISED.format(tool=tool, why=why)


# Local automation: it runs only on developers' machines.
_LOCAL_ONLY = ("it runs only from", "it runs only in a git hook")
_LOCAL = (*_LOCAL_ONLY, ON_LABEL)


def _automate(why: str) -> tuple[str, ...]:
    """How to make a run that cannot gate gate (`policy/local_automation.toml`)."""
    hints = policy_tables.load("local_automation")["hints"]
    return tuple(found["hint"] for found in hints if found["contains"] in why)[:1]


# Checks a scheduled run fully meets (docs/rules.md section 5).
SCHEDULE_ACCEPTED = frozenset({"fuzz-testing", "mutation-testing", "dependency-audit", "link-check"})


_ADVISED = "{tool} runs in CI but cannot fail it ({why})"
# A command naming the tool that checks no code (upstream #476).
_INERT = "{tool} runs in CI but checks nothing ({why})"
# A tool whose own settings leave it nothing to check (upstream #477); replaces "CI does not run it".
_SETTLED = "CI runs {tools}, but its settings leave it nothing to check"


def _reached(result: Result, answer: UnitAnswer, *, allow_unknown: bool) -> Result:
    """A pass or warning whose tools reach only part of the code fills by that share and names missed folders
    (upstream #333). Unknown reach is an error unless `allow_unknown`, which counts it as reached."""
    gated, late = getattr(answer, "reach", None), getattr(answer, "late_reach", None)
    if AFTER_MERGE_CAUSE in result.causes:
        gated = late  # nothing gates: the runs after merge are the strongest
    if result.status not in _IN_EFFECT or not isinstance(gated, Reach):
        return result
    # The strongest tool wins, per file: code only runs after merge reach warns; code no run reaches fails. Each part
    # takes the lines its tools give (#937), from what the judge gave the code before its reach.
    base = result.histogram
    found = late if hasattr(answer, "late_reach") else gated  # None: the runs after merge reach the rest
    language = answer.language
    missed = () if found is None else found.missed
    late_only = _only_late(gated.missed, missed)
    said = _said(missed, late_only, gated.lines, language)
    unread = tuple(_lines(_UNREAD, place, lines, gated.lines, language) for place, lines in gated.unread)
    if unread and not allow_unknown:
        if not missed:
            return unknown(f"what its runs reach of the {language} code", gated.reasons, *unread, *said)
        # Code no run reaches fails, whatever else is unread (docs/rules.md section 1, rule 1); it says why.
        said = (*(reworded(f"{UNREAD}{why}", why) for why in gated.reasons), *unread, *said)
        unread = ()
    result = replace(result.with_details(*said, *unread), share=gated.share)
    if found is None or not missed:
        return _late_lifted(result, base, late_only, answer, allow_unknown=allow_unknown)
    return _unreached(result, base, missed, gated.share, found.share)


def _late_lifted(
    result: Result, base: Histogram, late_only: tuple[tuple[str, int], ...], answer: UnitAnswer, *, allow_unknown: bool
) -> Result:
    """`result`, warning where only runs after merge reach the code `late_only` names: unknown where a job not read may
    gate it before merge (docs/rules.md section 1, rule 2)."""
    late = _late_only(result, base, late_only)
    if late is result:
        return result
    asks = f"whether a run before merge reaches the {answer.language} code"
    return lifted(late, getattr(answer, "unknowns", ()), asks, allow_unknown=allow_unknown)


def _unsettled(result: Result, answer: UnitAnswer, *, allow_unknown: bool) -> Result:
    """A pass or warning resting on settings not read: whether it holds is unknown, keeping what it found as its
    floor (docs/rules.md section 1, rule 3)."""
    if result.status not in _IN_EFFECT or allow_unknown or not isinstance(answer, UnreadSettings):
        return result
    if not (unread := answer.unread_settings()):
        return result
    asked = f"{result.message}, but whether its settings leave it in effect"
    found = unknown(asked, unread, *result.details, because="a setting is not read")
    return replace(found, floor=result.fill, share=result.share)


def _only_late(gated: tuple[tuple[str, int], ...], missed: tuple[tuple[str, int], ...]) -> tuple[tuple[str, int], ...]:
    """The places the gating runs miss that runs after merge reach, each with its lines less those no run reaches in
    it (`missed`): a place is named by what its runs miss, so the two name the same code differently."""
    rest = (
        (place, lines - sum(lost for inside, lost in missed if PurePosixPath(inside).is_relative_to(place)))
        for place, lines in gated
    )
    return tuple((place, lines) for place, lines in rest if lines)


def _late_only(result: Result, base: Histogram, late_only: tuple[tuple[str, int], ...]) -> Result:
    """The result, warned when some code is reached only after merge: the code gated before merge keeps its lines
    (`base`), the rest takes after merge's cause beside them (#930, #937)."""
    if not late_only:
        return result
    places = ", ".join(place for place, _ in late_only)
    message = f"{result.message}, but only after merge on {places}"
    causes = tuple(dict.fromkeys((AFTER_MERGE_CAUSE, *result.causes)))
    lines = merged(scaled(base, result.share), scaled(adding(base, AFTER_MERGE_CAUSE), 1.0 - result.share))
    return relined(result, lines, status=Status.WARN, message=message, causes=causes)


def _unreached(
    result: Result, base: Histogram, missed: tuple[tuple[str, int], ...], share: float, late_share: float
) -> Result:
    """The result failed for code no run reaches, keeping the lines of what the runs reach (#937): code gated before
    merge keeps its own (`base`), code only runs after merge reach takes after merge's beside them."""
    # Code no run reaches fails, whether it is a unit of its own or a folder in one (ground-truth rule, 2026-12-08):
    # the slot keeps what the runs reach, as if the missed code were a failing unit beside it.
    where = "on none of this code" if late_share <= 0 else "not on all the code"
    reach_it = f"make its runs reach {', '.join(place for place, _ in missed)} too"
    late = scaled(adding(base, AFTER_MERGE_CAUSE), late_share - share)
    lines = merged(scaled(base, share), late, ((("absent",), 1.0 - late_share),))
    message = f"{result.message}, but {where}"
    return relined(result, lines, status=Status.FAIL, message=message, causes=()).with_details(reach_it)


def _said(
    missed: tuple[tuple[str, int], ...], late_only: tuple[tuple[str, int], ...], total: int, language: str
) -> tuple[str, ...]:
    """The details for code no run reaches, then for code only runs after merge reach."""
    return (
        *(_lines(_MISSED, place, lines, total, language) for place, lines in missed),
        *(_lines(_LATE, place, lines, total, language) for place, lines in late_only),
    )


def _lines(template: str, place: str, lines: int, total: int, language: str) -> str:
    return template.format(place=place, lines=lines, percent=round(100 * lines / total), language=language)


_MISSED = "no run reaches {place} ({lines} lines, {percent}% of the {language} lines)"
_LATE = "only runs after merge reach {place} ({lines} lines, {percent}% of the {language} lines)"
_UNREAD = "whether a run reaches {place} is not known ({lines} lines, {percent}% of the {language} lines)"


def _found[A: UnitAnswer](
    languages: frozenset[str], context: Context, answers: Callable[[str, Facts], LanguageAnswers[A]]
) -> _Found[A]:
    found: _Found[A] = []
    # A unit of tests is auxiliary code as a whole (docs/rules.md section 3).
    roles = {unit: (implied(role),) for unit, role in auxiliary_unit_roles(context.facts).items()}
    for language in sorted(languages & context.structure.languages_and_formats):
        answered = answers(language, context.facts)
        for answer in answered.units:
            about = tuple(answered.auxiliary.get(answer.unit, ()))
            found.append((answer, about or roles.get(answer.unit, ()), about))  # pragma: no mutate (None reads as ())
        found += [(answer, named, named) for answer, named in answered.apart]
    return found


def judged[A: UnitAnswer](
    languages: frozenset[str],
    context: Context,
    answers: Callable[[str, Facts], LanguageAnswers[A]],
    judge: Judge[A],
    check: str,
) -> Result:
    """The policy's judgement of each of `languages` in each unit; one result when they agree.

    A language the practice skips (C in a C++ project) is left out beside judged ones. Auxiliary code is
    labelled; its FAIL is a FAIL. Places get their ecosystem names from `by_ecosystem`.
    """
    found = _found(languages, context, answers)
    about: _About = {(answer.language, answer.unit, named): selected for answer, named, selected in found}
    results = _results(found, context, judge, check)
    none = "no unit of the project is written in these languages"
    folded = combined(_merged(results), label=_label, none=none)
    units = dict.fromkeys(unit for _, unit, _ in results)
    return replace(
        folded,
        places=tuple(place for unit in units for place in _placed(unit, results, found, about, context.facts)),
    )


def _results[A: UnitAnswer](found: _Found[A], context: Context, judge: Judge[A], check: str) -> dict[_Place, Result]:
    """Each answer's judgement, with its reach and breaches, by place."""
    return {
        (answer.language, answer.unit, named): _result(answer, about, context, judge, check)
        for answer, named, about in found
    }


def _result[A: UnitAnswer](answer: A, about: tuple[str, ...], context: Context, judge: Judge[A], check: str) -> Result:
    """One answer's judgement, with its reach and breaches; `about`: what named the code it is about."""
    allow_unknown = context.options.allow_unknown
    if check in SHOWN_SKIPPED and (own := _own_code(about)):
        return Result.skipped(f"not asked of the {own.lower()}'s code")
    skipped = _skipped(answer, context.facts, check)
    if skipped and _wholly_skipped(answer, context.facts, check, about):  # pragma: no mutate (about is () here)
        return Result.skipped(*skipped)
    result = _reached(
        not_enforced(judge(answer, allow_unknown=allow_unknown), answer, check),
        answer,
        allow_unknown=allow_unknown,
    ).with_details(*skipped)
    result = _unsettled(result, answer, allow_unknown=allow_unknown)
    judged = result.status
    result = breached(result, context.facts, answer.language, answer.unit, check, _tools_ran(answer), about)
    # The files a suppression breaches: their lines are lost already, and no later step counts them again.
    # `lost_` only takes paths out of this place's files: a wider unit or `about` (None: every file) adds none of them.
    lost_ = breaching_files(
        context.facts,
        answer.language,
        answer.unit,  # pragma: no mutate (above)
        check,
        # For the practices and compiled checks it serves, the tools run wherever the code is built: what ran is
        # passed, never needed.
        _tools_ran(answer),  # pragma: no mutate
        about,  # pragma: no mutate (above)
    )
    result, unset = _set_on_part(result, judged, answer, context.facts, lost_, about)
    return _compiled(result, judged, answer, context, check, lost_ | unset, about)


def _wholly_skipped(answer: UnitAnswer, facts: Facts, check: str, about: tuple[str, ...]) -> bool:
    """Whether `check` skips all of the code the answer is about. No check that skips files is asked of named code, so
    `about` is () here today."""
    return not product_files(answer.language, answer.unit, facts, check, about)  # pragma: no mutate (above)


def _skipped(answer: UnitAnswer, facts: Facts, check: str) -> tuple[str, ...]:
    """What `check` skips of the answer's code (`policy/skipped_files.toml`, docs/rules.md section 4), by kind: why,
    and its files and lines."""
    by_kind: dict[str, list[SourceFile]] = {}
    for source in skipped_files(answer.language, answer.unit, facts, check):
        by_kind.setdefault(skipped_kind(source.path, facts), []).append(source)
    return tuple(
        f"{skipped_why(kind)}: {files(sorted(source.path for source in found))} "
        f"({counted(sum(source.lines for source in found), 'line')}) not asked"
        for kind, found in by_kind.items()
    )


_UNSET = "apply the setting to every target compiling them (docs/reading.md)"


def _set_on_part(
    result: Result, judged: Status, answer: UnitAnswer, facts: Facts, lost_: frozenset[str], about: tuple[str, ...]
) -> tuple[Result, frozenset[str]]:
    """A pass or warning that fails for the files a target compiles without the setting it found (#938): their lines
    are absent, the rest keep theirs; with those files, which no later step counts again. Files `lost_` already are
    not counted."""
    # Only practices scope their settings by target (`PracticeAnswer.unset`); tool runs miss those files by reach.
    files = frozenset(getattr(answer, "unset", ()))
    if judged not in (Status.PASS, Status.WARN) or not files:
        return result, frozenset()
    found = product_files(answer.language, answer.unit, facts, auxiliary=about)
    sources = [source for source in found if source.path not in lost_]
    missing = [source for source in sources if source.path in files]
    if not (without := sum(source.lines for source in missing)):
        return result, frozenset()
    kept = 1 - without / sum(source.lines for source in sources)
    joined = " and" if result.status is Status.FAIL else ", but"
    paths = sorted(source.path for source in missing)
    more = len(paths) - _FILES_SHOWN
    said = (*paths[:_FILES_SHOWN], *([f"and {more} more"] if more > 0 else ()))
    message = f"{result.message}{joined} {_compiling(answer, paths)} {counted(len(paths), 'file')} without the setting"
    failed = relined(result, lost(result.histogram, kept), status=Status.FAIL, message=message, causes=())
    return failed.with_details(*said, _UNSET), frozenset(paths)


def _compiling(answer: UnitAnswer, paths: Iterable[str]) -> str:
    """`app compiles`, `app and lib compile`, `4 targets compile`: the targets compiling `paths` without the setting
    (#727), up to `_TARGETS_SHOWN` by name."""
    shown = frozenset(paths)
    targets = sorted({target for path, target in getattr(answer, "without", ()) if path in shown})
    if not targets:
        return "a target compiles"
    if len(targets) > _TARGETS_SHOWN:
        return f"{len(targets)} targets compile"
    return f"{both(targets)} {'compiles' if len(targets) == 1 else 'compile'}"


_FILES_SHOWN = 5
_TARGETS_SHOWN = 3
_COMPILE = "compile each in a CI build, or remove it"
_LIST = "list each target's sources by name, or compile each file in a CI build"


def _compiled(
    result: Result,
    judged: Status,
    answer: UnitAnswer,
    context: Context,
    check: str,
    lost_: frozenset[str],
    about: tuple[str, ...],
) -> Result:
    """A check of what the build compiles (`policy/compiled_sources.toml`) that was `judged` a pass, warning or unknown,
    failed for the product files no CI build compiles (#717), beside any suppression that failed it already; the
    slot keeps the share of the lines a build may compile. Where a target's sources were not all read, whether they
    are compiled is unknown: an error, unless unknowns are allowed. Files `lost_` already are not counted."""
    if judged in (Status.FAIL, Status.SKIP) or check not in policy_tables.load("compiled_sources")["checks"]:
        return result
    found = uncompiled(answer.language, answer.unit, context.facts, lost=lost_, auxiliary=about)
    if found is None or (found.unread and (context.options.allow_unknown or judged is Status.UNKNOWN)):
        return result
    more = len(found.files) - _FILES_SHOWN
    said = (*found.files[:_FILES_SHOWN], *([f"and {more} more"] if more > 0 else ()))
    joined = " and" if result.status is Status.FAIL else ", but"
    files = counted(len(found.files), "file")
    if found.unread:
        return _not_known(result, f"{joined} whether a CI build compiles {files}", found.unread, said)
    message = f"{result.message}{joined} no CI build compiles {files}"
    kept = lost(result.histogram, found.compiled)  # the lines no build compiles are absent; the rest keep theirs (#937)
    return relined(result, kept, status=Status.FAIL, message=message, causes=()).with_details(*said, _COMPILE)


def _not_known(result: Result, question: str, targets: tuple[str, ...], said: tuple[str, ...]) -> Result:
    """The error for files a target whose sources were not read may compile; a result that failed already stays
    failed, and says it too."""
    unread = [f"the sources of {target}" for target in targets]
    if result.status is Status.FAIL:
        failed = replace(result, message=f"{result.message}{question} is not known")
        return failed.with_details(*(f"{UNREAD}{each}" for each in unread), *said, _LIST)
    return unknown(f"{result.message}{question}", unread, *said, _LIST, because="a target's sources are not read")


def _merged(results: Mapping[_Place, Result]) -> dict[_Place, Result]:
    """Merge a unit's languages with equal results and auxiliary names into one place (`JavaScript and TypeScript`)."""
    groups: dict[tuple[str, Result, tuple[str, ...]], list[str]] = {}
    for (language, unit, named), result in results.items():
        groups.setdefault((unit, result, named), []).append(language)
    return {(together(sorted(languages)), unit, named): result for (unit, result, named), languages in groups.items()}


def _tools_ran(answer: object) -> tuple[str, ...]:
    """The tools CI ran for an answer, if it is about tools."""
    return answer.tools_ran() if isinstance(answer, RanTools) else ()


def _placed[A: UnitAnswer](
    unit: str, results: Mapping[_Place, Result], found: _Found[A], about: _About, facts: Facts
) -> tuple[Placed, ...]:
    """One unit's results: a place for its product code and one for its auxiliary code, each with the tools that ran;
    the auxiliary place carries the names, so it weighs half and `--require-tier core` leaves it out."""
    here = [(place, result) for place, result in results.items() if place[1] == unit]
    product = {place: result for place, result in here if not place[2]}
    others = {place: result for place, result in here if place[2]}
    named = tuple(sorted({name for place in others for name in place[2]}))
    groups = _parts([(group, names) for group, names in ((product, ()), (others, named)) if group], about, facts)
    return tuple(
        Placed(
            ecosystem="",
            unit=unit,
            result=combined(
                {place[0]: result for place, result in group.items()},
                label=_with_names(names),
                none="",  # pragma: no mutate (only a group with languages is placed)
                weights=_lines_of(group, about, facts),
            ),
            tools=_tools_of(found, group),
            auxiliary=names,
            part=part,
        )
        for group, names, part in groups
    )


def _parts(
    groups: list[tuple[dict[_Place, Result], tuple[str, ...]]], about: _About, facts: Facts
) -> list[tuple[dict[_Place, Result], tuple[str, ...], float]]:
    """Each group with its names and its share of its code's lines in the unit, so that a unit split into product and
    auxiliary code weighs no more than whole; with no lines, the product code takes it all."""
    if len(groups) == 1:
        return [(*groups[0], 1.0)]
    counted = [(group, names, sum(_code_lines(place, about, facts) for place in group)) for group, names in groups]
    total = sum(count for _, _, count in counted)
    # With no lines, the product code (no names) takes it all.
    return [(group, names, count / total if total else float(not names)) for group, names, count in counted]


def _tools_of[A: UnitAnswer](found: _Found[A], places: Collection[_Place]) -> tuple[str, ...]:
    """The tools that ran on the code of these places, each once."""
    return tuple(
        dict.fromkeys(
            tool
            for answer, named, _ in found
            if (answer.language, answer.unit, named) in places
            for tool in _tools_ran(answer)
        )
    )


def _lines_of(places: Collection[_Place], about: _About, facts: Facts) -> dict[str, float] | None:
    """Each place's language's lines in its unit, to weigh it when several are folded; none for one language."""
    if len(places) < 2:
        return None
    return {place[0]: _code_lines(place, about, facts) for place in places}


def _code_lines(place: _Place, about: _About, facts: Facts) -> int:
    """The lines of the place's code: its language's product code in its unit, or the named code it is about."""
    language, unit, _ = place
    return sum(source.lines for source in product_files(language, unit, facts, auxiliary=about[place]))


def _asked[A: UnitAnswer](
    name: str, answers: Callable[[str, Facts], LanguageAnswers[A]], auxiliary_unit: Callable[[A], bool] | None
) -> Callable[[str, Facts], LanguageAnswers[A]]:
    """`answers` without the auxiliary units the check does not judge (see `answered_check`). Built when the checks
    are, at import: what it asks runs in `_asked_answers`, at each run."""
    return partial(_asked_answers, name, answers, auxiliary_unit)


def _asked_answers[A: UnitAnswer](
    name: str,
    answers: Callable[[str, Facts], LanguageAnswers[A]],
    auxiliary_unit: Callable[[A], bool] | None,
    language: str,
    facts: Facts,
) -> LanguageAnswers[A]:
    """The `answers` of `language` that check `name` judges: auxiliary units when `auxiliary_unit` keeps them, or by
    default unless the check is in `NOT_FOR_AUXILIARY`; code apart (named, or tests beside the product) only when the
    check is asked of auxiliary code. An ecosystem's own code shows a product-only check as SKIP (`_results`)."""
    found = answers(language, facts)
    asked_apart = name not in NOT_FOR_AUXILIARY
    if auxiliary_unit is None and asked_apart:
        return found
    roles = auxiliary_unit_roles(facts)
    kept = tuple(
        answer
        for answer in found.units
        if _kept(name, found.auxiliary.get(answer.unit), answer.unit in roles, auxiliary_unit, answer)
    )
    apart = tuple(
        (answer, named) for answer, named in found.apart if asked_apart or (name in SHOWN_SKIPPED and _own_code(named))
    )
    return replace(found, units=kept, apart=apart)


def _kept[A: UnitAnswer](
    name: str, named: tuple[str, ...] | None, automatic: bool, auxiliary_unit: Callable[[A], bool] | None, answer: A
) -> bool:
    """Whether check `name` judges a unit's `answer`: code `--auxiliary` names only as an ecosystem's own code, to show
    a product-only check as SKIP; an automatic role's unit (`automatic`) or code auxiliary by its role (`by_role`)
    when `auxiliary_unit` keeps it (#714)."""
    if named and not by_role(named):
        return name in SHOWN_SKIPPED and _own_code(named) is not None
    return not (automatic or named) or (auxiliary_unit is not None and auxiliary_unit(answer))


def _own_code(named: tuple[str, ...]) -> str | None:
    """The label of the ecosystem whose own code (`Ecosystem.own_code`) the names include, if any: not asked the
    product-only checks, it shows them as SKIP (docs/rules.md section 3)."""
    owners = {ecosystem.label for ecosystem in registered() if ecosystem.own_code is not None}
    return next((name for name in named if name in owners), None)


def _hosted[A: UnitAnswer](judge: Judge[A], facts: Facts) -> Judge[A]:
    """`judge`, skipping C/C++ code another ecosystem's build compiles (see `OF_A_NATIVE_BUILD`)."""
    hosts = host_built(facts)

    def judging(answer: A, *, allow_unknown: bool) -> Result:
        if (host := hosts.get((answer.unit, answer.language))) is not None:
            return Result.skipped(f"built by its {host} build, not a C or C++ build of its own")
        return judge(answer, allow_unknown=allow_unknown)

    return judging


def _runner[A: UnitAnswer](
    name: str,
    handled: Callable[[], frozenset[str]],
    answers: Callable[[str, Facts], LanguageAnswers[A]],
    judge: Judge[A],
) -> Callable[[Context], Result]:
    """Run an answered check: judge each ecosystem's handled languages by `judge`."""

    def run(context: Context) -> Result:
        now = handled()
        by_ecosystem_ = {e: e.languages & now for e in registered() if e.languages & now}
        judging = _hosted(judge, context.facts) if name in OF_A_NATIVE_BUILD else judge
        return check_each_ecosystem(
            context,
            by_ecosystem_,
            lambda judged_languages, found: judged(judged_languages, found, answers, judging, name),
            asks=lambda _, judged_languages: judged_languages,
        )

    return run


def answered_check[A: UnitAnswer](
    *,
    name: str,
    description: str,
    answers: Callable[[str, Facts], LanguageAnswers[A]],
    judge: Judge[A],
    aspect: str | None = None,
    languages: Callable[[], frozenset[str]] | None = None,
    aliases: tuple[str, ...] = (),
    auxiliary_unit: Callable[[A], bool] | None = None,
) -> Check:
    """A check judging a question's answers by a policy, per ecosystem.

    It applies to the languages its `aspect`'s tools handle, or to `languages`. Auxiliary units (a cargo-fuzz crate)
    are judged when `auxiliary_unit` says so; by default unless the check is in `NOT_FOR_AUXILIARY`.
    """
    if languages is None:
        if aspect is None:
            raise TypeError("answered_check needs an aspect or languages")
        languages = handling(aspect)
    handled = component_cache(languages)
    run = _runner(name, handled, _asked(name, answers, auxiliary_unit), judge)
    return Check(name=name, description=description, run=run, languages_from=handled, aspect=aspect, aliases=aliases)


__all__ = [
    "NOT_FOR_AUXILIARY",
    "OF_A_NATIVE_BUILD",
    "answered_check",
    "auxiliary_unit_roles",
    "by_ecosystem",
    "check_each_ecosystem",
    "combined",
    "judged",
    "labelled",
    "not_enforced",
]
