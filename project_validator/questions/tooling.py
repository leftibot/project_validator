"""The shared question about a tool aspect, for one language in one unit: which known tools provide it, which CI
runs and at which levels, where the project defines them, and what could not be read. A practice's question is a
declaration over this (see `aspect_answers`).

Coverage, whose levels rank differently, has its own answer (`project_validator.questions.coverage`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, fields, replace
from typing import Any, TypedDict

from project_validator.facts import Facts
from project_validator.facts.auxiliary import selectors
from project_validator.facts.local import LOCAL
from project_validator.facts.paths import directory_of
from project_validator.facts.roles import role
from project_validator.facts.scopes import Place, applied
from project_validator.facts.structure import Unit, tests_unit
from project_validator.facts.testing import TEST
from project_validator.facts.tools import AFTER_MERGE, WEAKER, Tool, ToolRun, known_tools, owner, unscoped, within
from project_validator.questions import (
    Answer,
    LanguageAnswers,
    answer_dict,
    inert_runs,
    per_unit,
    runs_of,
    unapplied,
    unknowns_for,
    unsettled_by,
)
from project_validator.questions.reach import PATHED, Reach, reach


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownTool:
    """A known tool of the aspect: how it provides each level, whether it needs a project definition (its rules)
    because its defaults are not worth running, and whether it is required alongside the others."""

    name: str
    can: Mapping[str, str]
    needs_definition: bool = False
    required: bool = False
    # What defines how it provides the aspect, and the kinds it joins.
    describe: str = ""
    kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Ran:
    """A tool CI runs: the levels its runs provide, and the settings files they read."""

    name: str
    levels: frozenset[str]
    read: tuple[str, ...] = ()
    # Whether one of its runs names the rules it runs (see `Run.names_rules`).
    names_rules: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolAnswer:
    """Whether CI provides `aspect` at `level` for one language in one unit ("." for the project's root unit).

    `runs`: tools CI runs, with their levels. `defined`: files defining each known tool, run or not. `known`: every
    known tool of the aspect for the language. `auxiliary`: when only auxiliary code (scripts, docs, examples) is in
    the language, its roles; empty for product code."""

    aspect: str
    language: str
    unit: str = "."
    level: str
    answer: Answer
    auxiliary: tuple[str, ...] = ()
    runs: tuple[Ran, ...] = ()
    defined: tuple[tuple[str, tuple[str, ...]], ...] = ()
    known: tuple[KnownTool, ...] = ()
    unknowns: tuple[str, ...] = ()
    # Unknowns that may hide a known tool's definition (unread settings).
    unknown_definitions: tuple[str, ...] = ()
    # Unread settings of the tools providing the level, when each has some (`UnreadSettings`).
    unsettled: tuple[str, ...] = ()
    # Tools CI runs only where they cannot fail the pipeline, with why.
    advisory: tuple[tuple[str, str], ...] = ()
    # How much of the unit's product code those tools' runs reach, when not all (upstream #760).
    advisory_reach: Reach | None = None
    # Tools CI names only in commands that check no code, with why.
    inert: tuple[tuple[str, str], ...] = ()
    # Tools build settings run here, but not on every target compiling the language's files (see `scopes`).
    unapplied: tuple[str, ...] = ()
    # When every defining file here belongs to separate test units, those units.
    lent_by: tuple[str, ...] = ()
    # How much of the unit's product code the providing runs reach, when not all.
    reach: Reach | None = None
    # The same with runs only after merge added: code they alone reach takes their rung, a warning (the strongest
    # tool wins, per file).
    late_reach: Reach | None = None
    # Tests question only: test-like files in test data that no CI run runs (kept out of `defined`), and
    # whether the unit has code of its own (see `project_validator.facts.structure.CodeElsewhere`).
    fixtures: tuple[str, ...] = ()
    holds_code: bool = True
    # Tests question only: test files no run selects, when every run names paths (`pytest tests/a`; #889).
    unselected: tuple[str, ...] = ()
    # Tests question only: why those may run after all, a run naming paths not read (`pytest "$SUITE"`; #889).
    unread_selection: tuple[str, ...] = ()
    # What looks like a definition but defines nothing, each with where it is.
    placeholders: tuple[str, ...] = ()
    # Tests question only: native modules tested from their host language, when the unit has no tests of its own
    # language (see `project_validator.facts.testing.TestedThrough`).
    through: tuple[str, ...] = ()

    def unread_settings(self) -> tuple[str, ...]:
        return self.unsettled

    def providing(self, level: str | None = None) -> tuple[str, ...]:
        """The tools CI runs that provide `level` (default: the answer's)."""
        wanted = self.level if level is None else level
        return tuple(ran.name for ran in self.runs if wanted in ran.levels)

    def tools_ran(self) -> tuple[str, ...]:
        """Every tool CI ran for the aspect, once each, in order."""
        return tuple(dict.fromkeys(ran.name for ran in self.runs))

    def advised(self) -> tuple[tuple[str, str], ...]:
        """Tools CI runs only where they cannot fail the pipeline, with why."""
        return self.advisory

    def inert_tools(self) -> tuple[tuple[str, str], ...]:
        """Tools CI names only in commands that check no code, with why."""
        return self.inert

    def others(self) -> tuple[str, ...]:
        """Tools CI runs that do not provide the answer's level (a formatter that only rewrites files)."""
        return tuple(ran.name for ran in self.runs if self.level not in ran.levels)

    def read_by(self, tool: str) -> tuple[str, ...]:
        """The settings files CI's runs of `tool` read."""
        return next((ran.read for ran in self.runs if ran.name == tool), ())

    def definitions(self, tools: Iterable[str] | None = None) -> tuple[str, ...]:
        """The files that define the aspect for `tools` (default: every known tool)."""
        names = None if tools is None else set(tools)
        found = (path for name, paths in self.defined if names is None or name in names for path in paths)
        return tuple(dict.fromkeys(found))

    def undefined(self) -> tuple[str, ...]:
        """The tools CI runs at the answer's level that need a definition the project lacks: no file defines their
        rules, and no run of theirs names them."""
        given = {name for name, _ in self.defined} | {ran.name for ran in self.runs if ran.names_rules}
        needing = {tool.name for tool in self.known if tool.needs_definition} - given
        return tuple(name for name in self.providing() if name in needing)

    def required_idle(self) -> tuple[str, ...]:
        """The required tools CI does not run at the answer's level, when one is required."""
        providing = set(self.providing())
        return tuple(tool.name for tool in self.known if tool.required and tool.name not in providing)

    def how(self, level: str | None = None, *, besides: Iterable[str] = ()) -> tuple[str, ...]:
        """How each known tool except `besides` provides `level` (default: the answer's); a tool with no way given
        is never suggested: it provides the level only as part of something else (molecule's testinfra verifier), or
        another is recommended (uncrustify beside clang-format)."""
        wanted = self.level if level is None else level
        left_out = frozenset(besides)
        return tuple(tool.can[wanted] for tool in self.known if tool.can.get(wanted) and tool.name not in left_out)

    def names(self) -> tuple[str, ...]:
        """The known tools to name: those suggested, and those the project defines."""
        defined = {name for name, _ in self.defined}
        return tuple(tool.name for tool in self.known if any(tool.can.values()) or tool.name in defined)

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            level=self.level,
            runs={ran.name: {"levels": sorted(ran.levels), "read": list(ran.read)} for ran in self.runs},
            defined={name: list(paths) for name, paths in self.defined},
            known={
                tool.name: {"can": dict(tool.can), "needs_definition": tool.needs_definition, "required": tool.required}
                for tool in self.known
            },
            unknowns=list(self.unknowns),
            unknown_definitions=list(self.unknown_definitions),
            advisory=dict(self.advisory),
            # Only where some tool is named in a command that checks nothing (upstream #476).
            **({"inert": dict(self.inert)} if self.inert else {}),
            **({"unapplied": list(self.unapplied)} if self.unapplied else {}),
            # Only for the tests question's answers that have them (upstream #482).
            **({"fixtures": list(self.fixtures)} if self.fixtures else {}),
            **({} if self.holds_code else {"holds_code": False}),
        )


def _relevant(path: str, unit: str, facts: Facts, auxiliary: tuple[str, ...], *, configuration: bool) -> bool:
    """Whether a definition file applies to code in `unit`: one at or above the unit applies to all of it; one inside
    it (not in a nested unit) to part of it, unless that part is vendored or auxiliary code the answer is not about
    (fixtures, and examples for `configuration` files: see `Selectors.apart`)."""
    directory = directory_of(path)
    if within(unit, directory):
        return True
    named = selectors(facts).apart(path, unit if configuration else None)
    inside = within(directory, unit) and _owner(path, facts) == unit
    # A test in a CI folder still tests the unit (an action's self-test workflow, `uses: ./`).
    tests_in_ci = not configuration and named == "ci"
    return inside and role(path) != "vendored" and (not named or named in auxiliary or tests_in_ci)


def _owner(path: str, facts: Facts) -> str:
    """The innermost unit a file is part of."""
    return owner(path, [found.directory for found in facts.of(Unit)] or ["."])


def _ungating(
    asked: tuple[str, str], language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]
) -> Iterator[tuple[ToolRun, bool]]:
    """The runs of the `asked` aspect that cannot fail the pipeline, each with whether CI makes it at another level
    than asked. One it does (a rewrite after merge) is a run at its own level, late or not (upstream #730); one only
    developers make is no run of CI's."""
    aspect, level = asked
    for run in runs_of(aspect, language, unit, facts, auxiliary=auxiliary, advisory=True):
        yield run, run.job != LOCAL and level not in run.provides[aspect]


def _runs(
    asked: tuple[str, str], language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]
) -> tuple[Ran, ...]:
    """The tools CI runs for the `asked` aspect: the runs that can fail the pipeline, and those that provide another
    level than asked whether they can or not."""
    aspect, _ = asked
    lesser = (run for run, lesser in _ungating(asked, language, unit, facts, auxiliary) if lesser)
    levels: dict[str, set[str]] = {}
    read: dict[str, dict[str, None]] = {}
    ran = (*runs_of(aspect, language, unit, facts, auxiliary=auxiliary), *lesser)
    for run in ran:
        levels.setdefault(run.tool, set()).update(run.provides[aspect])
        read.setdefault(run.tool, {}).update(dict.fromkeys(run.read))
    naming = {run.tool for run in ran if run.names_rules}
    return tuple(
        Ran(name=name, levels=frozenset(found), read=tuple(read[name]), names_rules=name in naming)
        for name, found in levels.items()
    )


def _advisory(
    asked: tuple[str, str], language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...], ran: Iterable[Ran]
) -> tuple[tuple[str, str], ...]:
    """Tools whose runs cannot fail the pipeline and are no runs at a level of their own (see `_ungating`), each with
    why: those no run provides the asked level with and, of the runs only developers make, those CI does not run."""
    _, level = asked
    ran = tuple(ran)
    running = {found.name for found in ran}
    providing = {found.name for found in ran if level in found.levels}
    found = (run for run, lesser in _ungating(asked, language, unit, facts, auxiliary) if not lesser)
    return tuple(
        dict.fromkeys(
            (run.tool, run.advisory) for run in found if run.tool not in (running if run.job == LOCAL else providing)
        )
    )


def _advised_reach(
    asked: tuple[str, str],
    language: str,
    unit: str,
    facts: Facts,
    auxiliary: tuple[str, ...],
    named: tuple[tuple[str, str], ...],
) -> Reach | None:
    """How much of the unit's code the runs `named` as unable to fail the pipeline (see `_advisory`) reach, for
    aspects run on given paths: such a run is named for the code it reaches (upstream #760)."""
    if asked[0] not in PATHED or not named:
        return None
    found = (run for run, lesser in _ungating(asked, language, unit, facts, auxiliary) if not lesser)
    return reach(
        language, unit, facts, (run for run in found if (run.tool, run.advisory) in named), auxiliary=auxiliary
    )


def _really_run(
    aspect: str, language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...], ran: Iterable[Ran]
) -> set[str]:
    """The tools CI runs on the code for `aspect`, whether the run can fail it or not: none of them checks nothing
    for a version print beside (upstream #769). A run only developers make is no run of CI's."""
    advised = runs_of(aspect, language, unit, facts, auxiliary=auxiliary, advisory=True)
    return {*(found.name for found in ran), *(run.tool for run in advised if run.job != LOCAL)}


def _known(tool: Tool, aspect: str) -> KnownTool:
    definition = tool.definitions.get(aspect)
    return KnownTool(
        name=tool.name,
        can=tool.can[aspect],
        needs_definition=tool.needs_definition(aspect),
        required=aspect in tool.required,
        describe=definition.describe if definition is not None else "",
        kinds=definition.kinds if definition is not None else (),
    )


type _Defined = tuple[tuple[str, tuple[str, ...]], ...]


def _applies(aspect: str, facts: Facts, unit: str, auxiliary: tuple[str, ...]) -> Callable[[Tool, str], bool]:
    """Whether a file defining a tool's `aspect` applies to `unit` (or its auxiliary code)."""
    in_test_unit = tests_unit(facts)

    def applies(tool: Tool, path: str) -> bool:
        definition = tool.definitions.get(aspect)
        relevant = _relevant(path, unit, facts, auxiliary, configuration=aspect != TEST)
        return relevant or (definition is not None and definition.from_test_units and in_test_unit(path, unit))

    return applies


def _defined(
    aspect: str, known: tuple[Tool, ...], facts: Facts, at: Place, auxiliary: tuple[str, ...], runs: tuple[Ran, ...]
) -> _Defined:
    """Each known tool defined in files that apply to the unit (`at`), with those files: by their paths, and those the
    build scopes where it applies them (docs/reading.md); not one whose definitions count only where it runs
    (`Definition.own_runs`), when none of `runs` is its."""
    applies = _applies(aspect, facts, at[1], auxiliary)

    def kept(tool: Tool) -> tuple[str, ...]:
        definition = tool.definitions.get(aspect)
        scope = unscoped if definition is None else definition.scope
        paths = (path for path in tool.defined(aspect, facts) if applies(tool, path))
        return applied(paths, lambda path: scope(path, facts), at, facts)

    ran = {found.name for found in runs}
    alone = {tool.name for tool in known if (definition := tool.definitions.get(aspect)) and definition.own_runs}
    counted = (tool for tool in known if tool.name not in alone or tool.name in ran)
    found = ((tool.name, kept(tool)) for tool in counted)
    return tuple((name, paths) for name, paths in found if paths)


def _placeholders(
    aspect: str, known: tuple[Tool, ...], facts: Facts, unit: str, auxiliary: tuple[str, ...]
) -> tuple[str, ...]:
    """What looks like a known tool's definition but defines nothing, once each even when tools share it."""
    applies = _applies(aspect, facts, unit, auxiliary)
    definitions = ((tool, tool.definitions.get(aspect)) for tool in known)
    return tuple(
        dict.fromkeys(
            what
            for tool, definition in definitions
            if definition is not None
            for path, what in definition.placeholders(facts)
            if applies(tool, path)
        )
    )


def lending_units(defined: _Defined, facts: Facts, unit: str) -> tuple[str, ...]:
    """The test units holding every file in `defined`, when none is `unit`'s own; never for the root."""
    units = {found.directory: found.role for found in facts.of(Unit)}
    owners = {owner(path, units) for _, paths in defined for path in paths}
    if unit == "." or not owners or unit in owners or any(units.get(found) != "test" for found in owners):
        return ()
    return tuple(sorted(owners))


def _verdict(level: str, runs: tuple[Ran, ...], unknowns: tuple[str, ...]) -> Answer:
    return Answer.YES if any(level in ran.levels for ran in runs) else Answer.UNKNOWN if unknowns else Answer.NO


def _impossible(aspect: str, level: str, language: str, unit: str, auxiliary: tuple[str, ...]) -> ToolAnswer:
    """The answer when no known tool can provide `aspect` for `language`."""
    return ToolAnswer(
        aspect=aspect, language=language, unit=unit, level=level, answer=Answer.IMPOSSIBLE, auxiliary=auxiliary
    )


def tool_answer(
    aspect: str,
    level: str,
    language: str,
    facts: Facts,
    tools: Iterable[Tool],
    unit: str = ".",
    *,
    auxiliary: tuple[str, ...] = (),
) -> ToolAnswer:
    """Whether CI provides `aspect` at `level` for `language` in `unit` (or its `auxiliary` code); what `tools` can."""
    answer = _impossible(aspect, level, language, unit, auxiliary)
    if not (known := tuple(tool for tool in tools if aspect in tool.can and language in tool.languages)):
        return answer
    return replace(
        answer,
        runs=(runs := _runs((aspect, level), language, unit, facts, auxiliary)),
        answer=_verdict(level, runs, unknowns := unknowns_for(known, facts, language=language)),
        **_reaches(aspect, level, language, unit, facts, auxiliary),
        defined=(defined := _defined(aspect, known, facts, (language, unit), auxiliary, runs)),
        lent_by=lending_units(defined, facts, unit),
        placeholders=_placeholders(aspect, known, facts, unit, auxiliary),
        known=tuple(_known(tool, aspect) for tool in known),
        unknowns=unknowns,
        **_settings_unread(known, facts, language, {ran.name for ran in runs if level in ran.levels}),
        advisory=(advisory := _advisory((aspect, level), language, unit, facts, auxiliary, runs)),
        advisory_reach=_advised_reach((aspect, level), language, unit, facts, auxiliary, advisory),
        inert=inert_runs(known, language, facts, _really_run(aspect, language, unit, facts, auxiliary, runs)),
        unapplied=unapplied(aspect, language, unit, facts, auxiliary=auxiliary),
    )


class _SettingsUnread(TypedDict):
    """An answer's fields for the settings not read: of any known tool, and those of the runs its answer rests on."""

    unknown_definitions: tuple[str, ...]
    unsettled: tuple[str, ...]


def _settings_unread(known: tuple[Tool, ...], facts: Facts, language: str, ran: set[str]) -> _SettingsUnread:
    """The settings of the `known` tools not read, and those of the tools `ran` names (see `unsettled_by`)."""
    return {
        "unknown_definitions": unknowns_for(known, facts, hiding=("settings",), language=language),
        "unsettled": unsettled_by(ran, known, facts),
    }


class _Reaches(TypedDict):
    """An answer's fields for how much of the unit's code its providing runs reach."""

    reach: Reach | None
    late_reach: Reach | None


def _reaches(aspect: str, level: str, language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]) -> _Reaches:
    """What the runs providing `level` reach, and what they reach with the runs only after merge (see `_reach`)."""
    return {
        "reach": _reach(aspect, level, language, unit, facts, auxiliary),
        "late_reach": _reach(aspect, level, language, unit, facts, auxiliary, late=True),
    }


def _reach(
    aspect: str,
    level: str,
    language: str,
    unit: str,
    facts: Facts,
    auxiliary: tuple[str, ...] = (),
    *,
    late: bool = False,
) -> Reach | None:
    """How much of the unit's code (or its `auxiliary` code) the runs providing `level` reach, for aspects run on
    given paths; `late` adds the runs only after merge."""
    if aspect not in PATHED:
        return None
    found = runs_of(aspect, language, unit, facts, auxiliary=auxiliary)
    advised = runs_of(aspect, language, unit, facts, advisory=True, auxiliary=auxiliary)
    # A weaker run (unmaintained, or correcting what it can) is in effect (it warns): what it reaches counts.
    found = (*found, *(run for run in advised if run.advisory.startswith(WEAKER)))
    if late:
        found = (*found, *(run for run in advised if run.advisory.startswith(AFTER_MERGE)))
    return reach(language, unit, facts, (run for run in found if level in run.provides[aspect]), auxiliary=auxiliary)


type LanguageToolAnswers = LanguageAnswers[ToolAnswer]


def aspect_answers(aspect: str, level: str) -> Callable[[str, Facts], LanguageToolAnswers]:
    """For a language: whether CI provides `aspect` at `level` in each unit that has it."""

    def answer(language: str, facts: Facts) -> LanguageToolAnswers:
        tools = known_tools()
        return per_unit(
            language,
            facts,
            lambda unit, roles: tool_answer(aspect, level, language, facts, tools, unit, auxiliary=roles),
            apart=True,
        )

    return answer


def extended[A: ToolAnswer](
    answers: Callable[[str, Facts], LanguageToolAnswers], extend: Callable[[ToolAnswer, Facts], A]
) -> Callable[[str, Facts], LanguageAnswers[A]]:
    """`answers` with each unit's answer made the question's own by `extend`: a tool answer with what the question
    adds (see `with_fields`)."""

    def answer(language: str, facts: Facts) -> LanguageAnswers[A]:
        found = answers(language, facts)
        units = tuple(extend(unit, facts) for unit in found.units)
        apart = tuple((extend(unit, facts), named) for unit, named in found.apart)
        return LanguageAnswers(language=found.language, units=units, auxiliary=found.auxiliary, apart=apart)

    return answer


def with_fields[A: ToolAnswer](kind: type[A], asked: ToolAnswer, **added: Any) -> A:
    """`asked` as a `kind`, a tool answer with the fields `added`."""
    return kind(**{field.name: getattr(asked, field.name) for field in fields(asked)}, **added)


__all__ = [
    "KnownTool",
    "LanguageToolAnswers",
    "Ran",
    "ToolAnswer",
    "aspect_answers",
    "extended",
    "lending_units",
    "tool_answer",
    "with_fields",
]
