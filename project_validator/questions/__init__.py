"""Questions: queries over the fact database, each answering one thing per language (or format) in each unit.

Answers are the stable, machine-readable interface (`--answers`); checks judge them by a policy and never read
extractors (see docs/architecture.md). Helpers every question needs live here.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from project_validator.components import known
from project_validator.core import Detail
from project_validator.ecosystems import Kind
from project_validator.facts import Facts, Unknown
from project_validator.facts.auxiliary import Selectors, code_label, selectors
from project_validator.facts.scopes import applied, missed, unset_by
from project_validator.facts.structure import SourceFile, Unit, tests_unit
from project_validator.facts.testing import TEST
from project_validator.facts.tools import InertRun, Tool, ToolRun, owner


class Answer(enum.StrEnum):
    """`impossible`: no known tool can provide it for the language. `unknown`: something that could provide it was
    not read (see `project_validator.facts.Unknown`)."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"
    IMPOSSIBLE = "impossible"


class Answered(Protocol):
    def as_dict(self) -> dict[str, object]: ...


@runtime_checkable
class RanTools(Protocol):
    def tools_ran(self) -> tuple[str, ...]:
        """Every tool CI ran for the practice in this unit, each once, in order."""
        ...


@runtime_checkable
class UnreadSettings(Protocol):
    def unread_settings(self) -> tuple[str, ...]:
        """What was not read of the settings that what was found rests on: each may weaken it, so a pass or warning
        is unknown (docs/rules.md section 1, rule 3)."""
        ...


@runtime_checkable
class InertTools(Protocol):
    def inert_tools(self) -> tuple[tuple[str, str], ...]:
        """Tools CI names for the practice only in commands that check no code, with why (see `InertRun`)."""
        ...


@runtime_checkable
class AdvisedTools(Protocol):
    def advised(self) -> tuple[tuple[str, str], ...]:
        """Tools CI runs for the practice only where they cannot fail the pipeline, with why (`"allow_failure"`)."""
        ...


class UnitAnswer(Answered, Protocol):
    @property
    def unit(self) -> str: ...

    @property
    def language(self) -> str: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class LanguageAnswers[A: UnitAnswer]:
    """A question's answers for one language, one per unit that has it.

    When only `--auxiliary` code has the language, there is one answer per unit with such code, and `auxiliary` maps
    each unit to what named it, so the judging layer makes the answers advisory. `apart`: answers about named code
    beside a unit's product code of the language, each with what named it (#714).
    """

    language: str
    units: tuple[A, ...]
    auxiliary: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    apart: tuple[tuple[A, tuple[str, ...]], ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "language": self.language,
            "units": [unit.as_dict() for unit in self.units],
            "auxiliary": {unit: list(roles) for unit, roles in self.auxiliary.items()},
            **(
                {"apart": [{**answer.as_dict(), "named": list(named)} for answer, named in self.apart]}
                if self.apart
                else {}
            ),
        }


def units_of(language: str, facts: Facts) -> tuple[str, ...]:
    """The units whose own (not vendored, not `--auxiliary`) code has `language` or format.

    Role does not matter: a `tools/` unit is held to every practice, like the product. A project with no units is one
    unit, its root.
    """
    units = facts.of(Unit)
    if not units:
        return (".",)
    return tuple(unit.directory for unit in units if language in unit.languages or language in unit.formats)


def auxiliary_units_of(language: str, facts: Facts, *, tests: bool = True) -> dict[str, tuple[str, ...]]:
    """The units whose auxiliary code (never vendored code) is in `language`, each with what named that code: names,
    and test code unless not `tests` (`code_label`)."""
    units = [found.directory for found in facts.of(Unit)]
    named = selectors(facts)
    found: dict[str, set[str]] = {}
    for source in facts.of(SourceFile):
        by = code_label(named, source.path, language, source.role) if tests else named.matching(source.path, language)
        if source.language == language and not source.vendored and by:
            found.setdefault(owner(source.path, units), set()).add(by)
    return {unit: tuple(sorted(by)) for unit, by in sorted(found.items())}


def per_unit[A: UnitAnswer](
    language: str,
    facts: Facts,
    answer: Callable[[str, tuple[str, ...]], A],
    *,
    apart: bool = False,
    tests: bool = True,
) -> LanguageAnswers[A]:
    """The answer for `language` in each unit that has it, and in each unit whose code in it is all auxiliary.

    `answer` gets the unit and what named the auxiliary code (empty for the product's code). With `apart`, named code
    beside a unit's product code of the language gets an answer of its own (see `LanguageAnswers.apart`); test code
    too, unless not `tests` (an answer that holds its tests' own: data-wellformed).
    """
    auxiliary = auxiliary_units_of(language, facts, tests=tests)
    units = units_of(language, facts)
    beside = tuple((answer(unit, named), named) for unit, named in auxiliary.items() if apart and unit in units)
    # A unit of named code alone is an auxiliary unit of its own (docs/rules.md section 3, #714).
    alone = {unit: named for unit, named in auxiliary.items() if unit not in units}
    answers = (*(answer(unit, ()) for unit in units), *(answer(unit, named) for unit, named in alone.items()))
    return LanguageAnswers(language=language, units=answers, auxiliary=alone, apart=beside)


def language_wide[A: UnitAnswer](language: str, facts: Facts, answer: Callable[[], A | None]) -> LanguageAnswers[A]:
    """A whole-project answer, as the root unit's (`answer` returns None when it does not apply to the language).

    When only auxiliary code is in the language, the answer is about that code.
    """
    found = answer()
    units = () if found is None else (found,)
    if found is None or units_of(language, facts):
        return LanguageAnswers(language=language, units=units)
    named = sorted({name for names in auxiliary_units_of(language, facts).values() for name in names})
    return LanguageAnswers(language=language, units=units, auxiliary={".": tuple(named)} if named else {})


def _auxiliary(run: ToolRun, language: str, concerns: frozenset[str], named: Selectors) -> bool:
    """Whether a run is only in auxiliary code the answer is not about (`concerns`: what named the code it is about)."""
    by = {named.matching(scope, language, directory=True) for scope in run.scope}
    return bool(by) and "" not in by and not (by & concerns)


def inert_runs(
    known: Iterable[Tool], language: str, facts: Facts, running: Iterable[str]
) -> tuple[tuple[str, str], ...]:
    """The `known` tools CI names for `language` only in commands that check no code, with why; not those `running`."""
    names, ran = {tool.name for tool in known}, set(running)
    return tuple(
        dict.fromkeys(
            (run.tool, run.reason)
            for run in facts.of(InertRun)
            if run.tool in names and run.tool not in ran and language in run.languages
        )
    )


def runs_of(
    aspect: str, language: str, unit: str, facts: Facts, *, auxiliary: Iterable[str] = (), advisory: bool = False
) -> tuple[ToolRun, ...]:
    """CI runs of tools providing `aspect` for `language` in `unit`.

    Runs only in `--auxiliary` code are left out unless the answer is about that code (`auxiliary`: what named it).
    Runs that cannot fail the pipeline are left out, or, with `advisory`, are the only ones returned. Runs that build
    settings start count where the build applies them, and do not reach the files a target compiles without them
    (see `scopes`, #938).
    """
    found = _runs_reaching(aspect, language, unit, facts, auxiliary, advisory=advisory)
    counted = applied(found, lambda run: run.reached, (at := (language, unit)), facts)
    by_tool: dict[str, list[ToolRun]] = {}
    for run in counted:
        by_tool.setdefault(run.tool, []).append(run)
    # A tool's runs together: a file a target of any build runs it on is analysed (`scopes.missed`).
    unset = {tool: unset_by(runs, lambda run: run.reached, at, facts, missed) for tool, runs in by_tool.items()}
    return tuple(replace(run, unset=unset[run.tool]) for run in counted)


def unapplied(aspect: str, language: str, unit: str, facts: Facts, *, auxiliary: Iterable[str] = ()) -> tuple[str, ...]:
    """Tools that build settings run in `unit`, but on no target compiling `language` there."""
    found = _runs_reaching(aspect, language, unit, facts, auxiliary, advisory=False)
    counted = {run.tool for run in runs_of(aspect, language, unit, facts, auxiliary=auxiliary)}
    return tuple(dict.fromkeys(run.tool for run in found if run.tool not in counted))


def _runs_reaching(
    aspect: str, language: str, unit: str, facts: Facts, auxiliary: Iterable[str], *, advisory: bool
) -> tuple[ToolRun, ...]:
    units = [found.directory for found in facts.of(Unit)] or ["."]
    concerns, named = frozenset(auxiliary), selectors(facts)
    in_test_unit = tests_unit(facts) if aspect == TEST else None
    return tuple(
        run
        for run in facts.of(ToolRun)
        if aspect in run.provides
        and language in run.languages
        and (run.covers(unit, units) or _in_test_unit(run, unit, in_test_unit))
        and not _auxiliary(run, language, concerns, named)
        and bool(run.advisory) == advisory
    )


def _in_test_unit(run: ToolRun, unit: str, in_test_unit: Callable[[str, str], bool] | None) -> bool:
    """Whether a test run is in a separate unit of tests that tests `unit` (see `facts.structure.Unit.tests`)."""
    return in_test_unit is not None and any(in_test_unit(scope, unit) for scope in run.scope)


def unknowns_for(
    tools: Iterable[Tool],
    facts: Facts,
    *,
    hiding: Iterable[str] = ("jobs", "commands", "settings"),
    reads: Iterable[str] = (),
    language: str | None = None,
) -> tuple[str, ...]:
    """What was not read that may hide one of `hiding` (a job, a command, or settings of `tools` or `reads`).

    With `language`, only what may hide that language's. Each is `subject: reason (origin)`.
    """
    read = {name for tool in tools for name in (tool.name, *tool.reads)} | set(reads)
    kinds = frozenset(hiding)
    return tuple(
        unread(fact)
        for fact in facts.of(Unknown)
        if fact.hides in kinds
        and (fact.hides != "settings" or read & set(fact.tools))
        and (language is None or not fact.languages or language in fact.languages)
    )


def unsettled_by(names: Collection[str], known: Iterable[Tool], facts: Facts) -> tuple[str, ...]:
    """The unread settings of the tools `names` names, when each has some: any may undo what they give (docs/rules.md
    section 1, rule 3)."""
    unread = [unknowns_for((tool,), facts, hiding=("settings",)) for tool in known if tool.name in names]
    return tuple(dict.fromkeys(each for found in unread for each in found)) if unread and all(unread) else ()


# The subject of what a CI configuration read only heuristically leaves out (see `ci.heuristic_notes`).
_HEURISTIC = "the jobs and commands:"


def unread_commands(
    facts: Facts, *, hiding: Iterable[str] = ("jobs", "commands"), language: str | None = None
) -> tuple[str, ...]:
    """Unread jobs or commands (or `hiding`), which may run any tool. A configuration read only heuristically hides
    none: each of its lines is read as a command."""
    hidden = unknowns_for((), facts, hiding=hiding, language=language)
    return tuple(found for found in hidden if not found.startswith(_HEURISTIC))


def unread(fact: Unknown) -> Detail:
    """What was not read, as a `subject: reason (origin)` detail at its origin."""
    return Detail.at(f"{fact.subject}: {fact.reason} ({fact.origin})", fact.origin)


def answer_dict(answer: UnitAnswer, verdict: Answer | None = None, /, **fields: object) -> dict[str, object]:
    """An answer as JSON-ready data: language, unit, verdict if any, then `fields`."""
    found: dict[str, object] = {"language": answer.language, "unit": answer.unit}
    if verdict is not None:
        found["answer"] = str(verdict)
    return {**found, **fields}


LANGUAGES: frozenset[Kind] = frozenset({"language"})
FORMATS: frozenset[Kind] = frozenset({"format"})
EVERY_KIND: frozenset[Kind] = LANGUAGES | FORMATS


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    """A question about the project, answered per language from the facts.

    `kinds` says whether it is about languages (default), formats, or both (hygiene such as formatting and linting).
    Questions are discovered, never listed.
    """

    name: str
    description: str
    answer: Callable[[str, Facts], Answered]
    kinds: frozenset[Kind] = LANGUAGES


def known_questions() -> tuple[Question, ...]:
    """Every question defined by a module of `project_validator.questions`."""
    return known(Question)


__all__ = [
    "EVERY_KIND",
    "FORMATS",
    "LANGUAGES",
    "AdvisedTools",
    "Answer",
    "Answered",
    "InertTools",
    "LanguageAnswers",
    "Question",
    "RanTools",
    "UnitAnswer",
    "UnreadSettings",
    "answer_dict",
    "auxiliary_units_of",
    "inert_runs",
    "known_questions",
    "language_wide",
    "per_unit",
    "runs_of",
    "unapplied",
    "units_of",
    "unknowns_for",
    "unread",
    "unread_commands",
    "unsettled_by",
]
