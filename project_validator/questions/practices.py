"""The settings questions: per language (and per compiler, where a practice is judged so), which settings a practice
asks for (strict warnings, warnings as errors) are met, and where."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from project_validator.facts import Facts
from project_validator.facts.practices import (
    Place,
    Practice,
    PracticeName,
    Requirement,
    advised,
    decided_in_ci,
    met,
    met_reaching,
    notes,
    practices_of,
    switched_off,
    unsettled,
)
from project_validator.facts.tools import InertRun, ToolRun, known_tools
from project_validator.questions import (
    EVERY_KIND,
    Answer,
    LanguageAnswers,
    Question,
    answer_dict,
    auxiliary_units_of,
    language_wide,
    units_of,
    unknowns_for,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Compiled:
    """For one compiler (None: none to tell apart), the requirements met (each with where) and those missing."""

    compiler: str | None
    found: tuple[tuple[str, tuple[str, ...]], ...]
    missing: tuple[str, ...]
    # Requirement -> what was found, when the evidence says more than its name.
    shown: tuple[tuple[str, str], ...] = ()
    # The files of the unit a target compiles without a requirement found (`met_reaching`, #938).
    unset: frozenset[str] = frozenset()
    # (file, target) for the targets compiling them without it (#727).
    without: frozenset[tuple[str, str]] = frozenset()
    # The requirements found that meet only the core (`Requirement.core_only`).
    core_only: frozenset[str] = frozenset()

    def as_dict(self) -> dict[str, object]:
        return {"compiler": self.compiler, "found": dict(self.found), "missing": list(self.missing)}

    @property
    def whole(self) -> bool:
        """Whether a requirement found meets more than the core."""
        return any(name not in self.core_only for name, _ in self.found)


@dataclass(frozen=True, slots=True, kw_only=True)
class PracticeAnswer:
    language: str
    unit: str
    practice: Practice
    answer: Answer
    compiled: tuple[Compiled, ...]
    unknowns: tuple[str, ...] = ()
    skipped: str | None = None
    # When not met: which parts (`Practice.parts`) are found and which are not.
    parts_found: tuple[str, ...] = ()
    parts_missing: tuple[str, ...] = ()
    # When not met: the requirements found that meet only the core (`Requirement.core_only`).
    core_found: tuple[str, ...] = ()
    # When not met: requirement -> paths where it is missing, and tool -> its configuration files for tools that would
    # meet one but never run (upstream #248).
    lacking: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # The requirements in `lacking` whose paths lower them rather than lack them (`Requirement.lowers`, #965).
    lowered: tuple[str, ...] = ()
    idle: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # When not met: missing requirements met only where CI can't fail, each with why.
    advisory: tuple[tuple[str, str], ...] = ()
    # When not met: tools that would meet a missing requirement but whose runs check nothing, each with why.
    inert: tuple[tuple[str, str], ...] = ()
    # What narrows the settings that meet requirements without cancelling them (`Requirement.noted`).
    notes: tuple[str, ...] = ()
    # When not met in a unit: requirements met elsewhere whose runs do not reach this unit's files of the language.
    unreached: tuple[str, ...] = ()
    # When not met: missing requirements found behind build options no CI build sets: the requirement, where, and the
    # definitions that would build it (upstream #772).
    switched_off: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    # When met: unread settings that may undo it (`UnreadSettings`).
    unsettled: tuple[str, ...] = ()

    @property
    def unset(self) -> frozenset[str]:
        """The files of the unit a target compiles without a requirement the practice found (#938); none for a
        practice that forbids a setting."""
        if self.practice.forbids:
            return frozenset()
        return frozenset().union(*(compiled.unset for compiled in self.compiled))

    @property
    def without(self) -> frozenset[tuple[str, str]]:
        """(file, target) for the targets compiling those files without it (#727)."""
        if self.practice.forbids:
            return frozenset()
        return frozenset().union(*(compiled.without for compiled in self.compiled))

    def unread_settings(self) -> tuple[str, ...]:
        return self.unsettled

    def advised(self) -> tuple[tuple[str, str], ...]:
        """What meets the practice only where CI can't fail, each with why (upstream #479)."""
        return self.advisory

    def inert_tools(self) -> tuple[tuple[str, str], ...]:
        """Tools that would meet the practice but whose runs check nothing, each with why (upstream #476, #477)."""
        return self.inert

    def found(self) -> tuple[str, ...]:
        """Every requirement met for some compiler, in order."""
        return tuple(dict.fromkeys(name for compiled in self.compiled for name, _ in compiled.found))

    def shown(self) -> tuple[str, ...]:
        """What meets each met requirement as the evidence shows it (`c_std=c11`), else its name."""
        return tuple(
            dict.fromkeys(
                dict(compiled.shown).get(name, name) for compiled in self.compiled for name, _ in compiled.found
            )
        )

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            practice=self.practice.name,
            compilers=[compiled.as_dict() for compiled in self.compiled],
            unknowns=list(self.unknowns),
        )


def _compiled(practice: Practice, facts: Facts, compiler: str | None, language: str, at: Place | None) -> Compiled:
    found: list[tuple[str, tuple[str, ...]]] = []
    missing: list[str] = []
    shown: list[tuple[str, str]] = []
    unset: set[str] = set()
    targets: set[tuple[str, str]] = set()
    core: set[str] = set()
    for requirement in practice.requirements(facts, compiler):
        found_for, unset_for, without_for = met_reaching(practice, requirement, facts, compiler, at=at)
        if evidence := tuple(where for where in found_for if not where.languages or language in where.languages):
            found.append((requirement.name, tuple(str(where) for where in evidence)))
            unset.update(unset_for)
            targets.update(without_for)
            if requirement.core_only:
                core.add(requirement.name)
            # Shown as found only when all of it says the same kind of thing (valgrind alone, not beside an ASan flag).
            if all(found_.shown for found_ in evidence) and (what := evidence[0].shown):
                shown.append((requirement.name, what))
        elif requirement.asked(facts, at):
            missing.append(requirement.name)
    return Compiled(
        compiler=compiler,
        found=tuple(found),
        missing=tuple(missing),
        shown=tuple(shown),
        unset=frozenset(unset),
        without=frozenset(targets),
        core_only=frozenset(core),
    )


def _met(practice: Practice, compiled: tuple[Compiled, ...]) -> bool:
    if practice.forbids:
        return not any(compiled_for.found for compiled_for in compiled)
    if practice.any_one:
        return any(compiled_for.whole for compiled_for in compiled)
    return bool(compiled) and all(not compiled_for.missing for compiled_for in compiled)


def _answer(practice: Practice, met: bool, unknown: bool) -> Answer:
    """Unknown when what was not read may hide a missing requirement met (or, for a forbidding practice, one found)."""
    in_doubt = met if practice.forbids else not met
    if in_doubt and unknown:
        return Answer.UNKNOWN
    return Answer.YES if met else Answer.NO


def _configured(tool: str, facts: Facts) -> tuple[str, ...]:
    """The files that configure the known tool `tool`."""
    known = (found for found in known_tools() if found.name == tool)
    return tuple(
        sorted(
            {path for found in known for definition in found.definitions.values() for path in definition.found(facts)}
        )
    )


Placed = tuple[tuple[str, tuple[str, ...]], ...]


def _lacking(
    practice: Practice, facts: Facts, compiled: tuple[Compiled, ...]
) -> tuple[Placed, tuple[str, ...], Placed]:
    """Where each missing requirement is missing (or lowered: those named second), and each tool that would meet one,
    configured but never run, with its configuration files."""
    missing = {name for compiled_for in compiled for name in compiled_for.missing}
    lacking: dict[str, tuple[str, ...]] = {}
    idle: dict[str, tuple[str, ...]] = {}
    lowered = []
    for requirement in practice.requirements(facts, None):
        if requirement.name not in missing:
            continue
        if requirement.lacking is not None and (where := tuple(requirement.lacking(facts))):
            lacking[requirement.name] = where
            lowered += [requirement.name] if requirement.lowers else []
        idle |= {tool: files for tool in requirement.tools if (files := _configured(tool, facts))}
    return tuple(lacking.items()), tuple(lowered), tuple(idle.items())


def _short_of(answer: PracticeAnswer, facts: Facts, at: Place | None) -> PracticeAnswer:
    """A practice not met (at `at`; None: anywhere), with what it falls short of: parts found and missing, and (unless
    it forbids settings) where requirements are missing and which tools are configured but idle."""
    practice = answer.practice
    found = tuple(part.name for part in practice.parts if met(practice, part, facts, None))
    missing = tuple(part.name for part in practice.parts if found and part.name not in found)
    lacking, lowered, idle = ((), (), ()) if practice.forbids else _lacking(practice, facts, answer.compiled)
    absent = {name for compiled in answer.compiled for name in compiled.missing}
    advisory = () if practice.forbids else _advisory(answer, facts, absent, at)
    inert = _inert(practice, facts, absent, answer.language)
    running = {run.tool for run in facts.of(ToolRun)} | dict(inert).keys()
    idle = tuple((tool, files) for tool, files in idle if tool not in running)
    return replace(
        answer,
        parts_found=found,
        parts_missing=missing,
        core_found=_core_found(answer.compiled),
        lacking=lacking,
        lowered=lowered,
        idle=idle,
        advisory=advisory,
        inert=inert,
        switched_off=() if practice.forbids else _switched_off(answer, facts),
    )


def _core_found(compiled: tuple[Compiled, ...]) -> tuple[str, ...]:
    """The requirements found that meet only the core, for any compiler (`Requirement.core_only`)."""
    return tuple(dict.fromkeys(name for each in compiled for name in sorted(each.core_only)))


def _switched_off(answer: PracticeAnswer, facts: Facts) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """The requirements missing for a compiler that are found for it behind build options no CI build sets, each
    place with the definitions that would build it."""
    found = (
        (requirement.name, where, definitions)
        for compiled in answer.compiled
        for requirement in answer.practice.requirements(facts, compiled.compiler)
        if requirement.name in compiled.missing
        for where, definitions in switched_off(requirement, facts, compiled.compiler)
    )
    return tuple(dict.fromkeys(found))


def _advisory(answer: PracticeAnswer, facts: Facts, absent: set[str], at: Place | None) -> tuple[tuple[str, str], ...]:
    """The `absent` requirements met (at `at`) only where CI can't fail or another setting cancels them, each with
    why."""
    practice = answer.practice
    requirements = (
        requirement for compiled in answer.compiled for requirement in practice.requirements(facts, compiled.compiler)
    )
    return tuple(
        dict.fromkeys(
            (found.name, why)
            for found in requirements
            if found.name in absent and (why := advised(found, facts, practice.reads, at))
        )
    )


def _inert(practice: Practice, facts: Facts, absent: set[str], language: str) -> tuple[tuple[str, str], ...]:
    """Tools that would meet an `absent` requirement but whose runs check nothing of `language` (`InertRun`), each
    with why."""
    tools = {tool for found in practice.requirements(facts, None) if found.name in absent for tool in found.tools}
    runs = (run for run in facts.of(InertRun) if run.tool in tools and language in run.languages)
    return tuple(dict.fromkeys((run.tool, run.reason) for run in runs))


def practice_answer(name: str, language: str, facts: Facts, unit: str | None = None) -> PracticeAnswer | None:
    """Whether CI or the build meets practice `name` for `language` (in `unit`, by what reaches it; None: anywhere);
    None when it does not apply."""
    if not (practices := practices_of(name, language)):
        return None
    practice = practices[0]
    here = unit or "."
    if (skipped := practice.skipped(facts)) is not None:
        return PracticeAnswer(
            language=language, unit=here, practice=practice, answer=Answer.IMPOSSIBLE, compiled=(), skipped=skipped
        )
    at = None if unit is None else (language, unit)
    compilers = practice.compilers(facts) if practice.compilers else (None,)
    compiled = tuple(_compiled(practice, facts, compiler, language, at) for compiler in compilers)
    met_ = _met(practice, compiled)
    unknowns = _unknowns(practice, facts, compilers, at, language, met_=met_)
    found = PracticeAnswer(
        language=language,
        unit=here,
        practice=practice,
        answer=_answer(practice, met_, bool(unknowns)),
        compiled=compiled,
        unknowns=unknowns,
        notes=_notes(practice, facts),
    )
    if met_:
        # A forbidding practice met is in doubt by `_answer` already.
        return replace(found, unsettled=() if practice.forbids else _unread_settings(practice, facts, compilers, at))
    unreached = () if at is None else _met_elsewhere(practice, facts, compiled)
    return _short_of(replace(found, unreached=unreached), facts, at)


def _asked(
    practice: Practice, facts: Facts, compilers: Sequence[str | None], at: Place | None
) -> tuple[tuple[Requirement, str | None], ...]:
    """The practice's requirements asked at `at`, each with its compiler."""
    return tuple(
        (found, compiler)
        for compiler in compilers
        for found in practice.requirements(facts, compiler)
        if found.asked(facts, at)
    )


def _reads(practice: Practice, asked: Iterable[tuple[Requirement, str | None]]) -> tuple[str, ...]:
    """What the practice reads, and the tools its requirements name (a linter run under an unsettled requirement)."""
    return (*practice.reads, *(tool for found, _compiler in asked for tool in found.tools))


def _unread_settings(
    practice: Practice, facts: Facts, compilers: Sequence[str | None], at: Place | None
) -> tuple[str, ...]:
    """The unread settings that may undo a met practice's requirements (docs/rules.md section 1, rule 3)."""
    asked = _asked(practice, facts, compilers, at)
    return unknowns_for((), facts, hiding=("settings",), reads=_reads(practice, asked))


def _unknowns(
    practice: Practice, facts: Facts, compilers: Sequence[str | None], at: Place | None, language: str, *, met_: bool
) -> tuple[str, ...]:
    """Why the practice's answer is not known: unread settings, unread jobs and commands where what CI runs could
    meet a requirement (`decided_in_ci`), and unless met, commands whose running is unsettled. Requirements not asked
    at `at` hide nothing: they could not make it missing."""
    asked = _asked(practice, facts, compilers, at)
    by_ci = any(decided_in_ci(found, facts, compiler) for found, compiler in asked)
    hiding = ("jobs", "commands", "settings") if by_ci else ("settings",)
    unknowns = unknowns_for((), facts, hiding=hiding, reads=_reads(practice, asked), language=language)
    if met_:
        return unknowns
    # Met only by commands whose running the checkout does not settle.
    found_unsettled = (why for found, _compiler in asked for why in unsettled(found, facts))
    return (*unknowns, *dict.fromkeys(found_unsettled))


def _notes(practice: Practice, facts: Facts) -> tuple[str, ...]:
    """The notes on the practice's requirements, once each."""
    return tuple(
        dict.fromkeys(why for found in practice.requirements(facts, None) for why in notes(practice, found, facts))
    )


def _met_elsewhere(practice: Practice, facts: Facts, compiled: tuple[Compiled, ...]) -> tuple[str, ...]:
    """Requirements missing in this unit for a compiler, yet met for that same compiler somewhere: what meets them
    misses this unit."""
    elsewhere = (
        requirement.name
        for compiled_for in compiled
        for requirement in practice.requirements(facts, compiled_for.compiler)
        if requirement.name in compiled_for.missing and met(practice, requirement, facts, compiled_for.compiler)
    )
    return tuple(dict.fromkeys(elsewhere))


def practice_answers(name: str) -> Callable[[str, Facts], LanguageAnswers[PracticeAnswer]]:
    """Per unit with the language's own code, by what reaches it (ground-truth rule, 2026-12-07); language-wide when
    only auxiliary code has it. Named code beside a unit's product code is reached as the unit is: it gets the unit's
    answer, apart (`LanguageAnswers.apart`, #714)."""

    def answers(language: str, facts: Facts) -> LanguageAnswers[PracticeAnswer]:
        units = units_of(language, facts)
        if not units or not practices_of(name, language):
            return language_wide(language, facts, lambda: practice_answer(name, language, facts))
        found = tuple(answer for unit in units if (answer := practice_answer(name, language, facts, unit)) is not None)
        named = auxiliary_units_of(language, facts)
        apart = tuple((answer, named[answer.unit]) for answer in found if answer.unit in named)
        return LanguageAnswers(language=language, units=found, apart=apart)

    return answers


warning_answers = practice_answers(PracticeName.WARNINGS)
error_answers = practice_answers(PracticeName.WARNINGS_AS_ERRORS)
hardening_answers = practice_answers(PracticeName.HARDENING)
extension_answers = practice_answers(PracticeName.EXTENSIONS)
out_of_source_answers = practice_answers(PracticeName.OUT_OF_SOURCE)
compile_commands_answers = practice_answers(PracticeName.COMPILE_COMMANDS)
top_level_guard_answers = practice_answers(PracticeName.TOP_LEVEL_GUARD)

WARNINGS_QUESTION = Question(
    name=PracticeName.WARNINGS,
    description="Which of the strict warning settings each language asks for are on?",
    answer=warning_answers,
)
HARDENING_QUESTION = Question(
    name=PracticeName.HARDENING,
    description="Which of the hardening settings each language asks for are on?",
    answer=hardening_answers,
)
WARNINGS_AS_ERRORS_QUESTION = Question(
    name=PracticeName.WARNINGS_AS_ERRORS,
    description="Do warnings fail the build for each language?",
    answer=error_answers,
    kinds=EVERY_KIND,
)
EXTENSIONS_QUESTION = Question(
    name=PracticeName.EXTENSIONS,
    description="Are compiler extensions to the language standard turned off for each compiled language?",
    answer=extension_answers,
)
OUT_OF_SOURCE_QUESTION = Question(
    name=PracticeName.OUT_OF_SOURCE,
    description="Does the build prevent in-source builds?",
    answer=out_of_source_answers,
)
COMPILE_COMMANDS_QUESTION = Question(
    name=PracticeName.COMPILE_COMMANDS,
    description="Does the build export compile_commands.json?",
    answer=compile_commands_answers,
)
TOP_LEVEL_GUARD_QUESTION = Question(
    name=PracticeName.TOP_LEVEL_GUARD,
    description="Are tests and developer-only settings guarded for use as a subproject?",
    answer=top_level_guard_answers,
)

__all__ = [
    "COMPILE_COMMANDS_QUESTION",
    "EXTENSIONS_QUESTION",
    "HARDENING_QUESTION",
    "OUT_OF_SOURCE_QUESTION",
    "TOP_LEVEL_GUARD_QUESTION",
    "WARNINGS_AS_ERRORS_QUESTION",
    "WARNINGS_QUESTION",
    "Compiled",
    "PracticeAnswer",
    "compile_commands_answers",
    "extension_answers",
    "out_of_source_answers",
    "practice_answer",
    "practice_answers",
    "top_level_guard_answers",
]
