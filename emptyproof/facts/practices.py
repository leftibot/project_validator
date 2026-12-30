"""Practices that ask for settings, such as `compiler-warnings` and `warnings-as-errors`.

A `Practice`, defined by the language's profile, asks for all of its `Requirement`s or any one. A requirement is met
by a CI command (`runs`, matched with its environment), by settings files (`requirement_reader`, heuristic), or by
facts its `found` picks out (for C and C++, the `CompilerOption`s of the compiler being judged). A setting the build
scopes counts in a unit where it reaches a target; the files other targets compile lack it (see `scopes`).
"""

from __future__ import annotations

import enum
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain

from emptyproof import policy_tables
from emptyproof.components import known
from emptyproof.facts import ActionStep, Command, Fact, Facts, Origin, Setting, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.conditions import NOT
from emptyproof.facts.expansion import action_repository
from emptyproof.facts.scopes import Reached, applied, own_sources, unset_by, without
from emptyproof.facts.scopes import unset as unset_files
from emptyproof.facts.settings import SettingsReader
from emptyproof.facts.tools import (
    NEW_FINDINGS_ONLY,
    InertRun,
    Scope,
    ToolRun,
    advisory_of,
    checks_nothing,
    known_tools,
    runs_nothing,
    undone,
    unscoped,
)
from emptyproof.text import Pattern


class PracticeName(enum.StrEnum):
    """The practices that ask for settings, named as their checks."""

    WARNINGS = "compiler-warnings"
    WARNINGS_AS_ERRORS = "warnings-as-errors"
    HARDENING = "hardening"
    EXTENSIONS = "compiler-extensions"
    SANITIZERS = "sanitizers"
    OUT_OF_SOURCE = "out-of-source-build"
    COMPILE_COMMANDS = "compile-commands"
    TOP_LEVEL_GUARD = "top-level-guard"


@dataclass(frozen=True, slots=True)
class Evidence:
    """Where a requirement is met, and what it needs that the build cannot decide (an option it is behind)."""

    where: str
    requires: frozenset[str] = frozenset()
    # What was found, when it says more than the requirement's name (`c_std=c11`).
    shown: str | None = None
    # The languages it meets the requirement for, when not all (fuzz targets reach only their own); empty is any.
    languages: frozenset[str] = frozenset()
    # The build targets it reaches, when the build scopes it (see `scopes`); None: wherever the practice is asked.
    reached: Reached | None = None

    def __str__(self) -> str:
        return f"{self.where} (when {' and '.join(sorted(self.requires))})" if self.requires else self.where


type Found = Callable[[Facts, str | None], Iterable[Evidence]]

type Place = tuple[str, str]
"""A language and a unit, where a practice is asked."""


def kept_defaults(
    units: Sequence[tuple[str, Reached]], lowered: Iterable[str], *, lowering: bool
) -> Iterator[Evidence]:
    """A compiler's default warnings, the core where warnings are on by default (docs/rules.md section 2), given that CI
    compiles: in each unit (its file, and what it reaches) no lowering setting reaches; with no unit read, the build's,
    unless a setting lowers them anywhere (#869, #870)."""
    if not units:
        yield from () if lowering else (Evidence("CI"),)
        return
    off = frozenset(lowered)
    for path, reached in units:
        if not reached.targets & off:
            yield Evidence(path, reached=reached)


def _nothing(_facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
    return iter(())


def _kept(_setting: Setting, _facts: Facts) -> str:
    return ""


def _everywhere(_facts: Facts, _at: Place | None) -> bool:
    return True


def _never(_run: ToolRun, _facts: Facts) -> bool:
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class Requirement:
    """A setting a practice asks for, `name`d as messages show it.

    Met by a CI command or reusable step `runs` matches, a run of one of `tools`, settings files where a
    `requirement_reader` matches `pattern` (default: `runs`), or the facts `found` returns for a compiler (None when
    the language has no compilers to tell apart)."""

    name: str
    runs: re.Pattern[str] | None = None
    pattern: re.Pattern[str] | None = None
    found: Found = _nothing
    # Tools whose runs meet it, however CI runs them (directly, via a Rake task or an action).
    tools: tuple[str, ...] = ()
    # What a run of `tools` must provide (`ToolRun.provides`) to meet it; empty: any run. biome's formatter and its
    # linter share a name (upstream #762).
    aspect: str = ""
    # Commands holding none of these texts are not searched with `runs`.
    hints: tuple[str, ...] = ()
    # Where it is missing (the modules that lack it), named when not met (upstream #248); with `lowers`, the files
    # that lower it (a compiler's default warnings turned down), named so (#965).
    lacking: Callable[[Facts], Iterable[str]] | None = None
    lowers: bool = False
    # Why another setting in scope cancels a settings-file match (`<RunAnalyzers>false</RunAnalyzers>`), else "":
    # in place but not enforced (upstream #477, #481).
    cancelled: Callable[[Setting, Facts], str] = _kept
    # What narrows a settings-file match without cancelling it (an analyzer category turned off), else "": shown beside
    # the requirement (upstream #477).
    noted: Callable[[Setting, Facts], str] = _kept
    # Whether a run of `tools` is undone by its command line or a setting it reads (`pytest -W ignore`, pytest's
    # `filterwarnings = ignore`): it meets nothing (#872).
    undone: Callable[[ToolRun, Facts], bool] = _never
    # Whether a tool run must fail on every finding; a run failing only on new findings (see `new_findings_only`) is
    # then in place but not enforced (upstream #487).
    every_finding: bool = False
    # The tools whose runs on a matched command decide which units and languages it meets the requirement for
    # (`lab -L` through its eslint run, `go test -race` through go test); empty: wherever the command is.
    reached_by: tuple[str, ...] = ()
    # Whether it is asked at a place (None: anywhere); found where not asked, it still counts (ThreadSanitizer in a
    # unit without threads).
    asked: Callable[[Facts, Place | None], bool] = _everywhere
    # Whether it meets only the core of the practice, not the rest (docs/rules.md section 2): standard fails on its
    # errors, not on the rules it only warns on (#907). Found alone, the practice is not met: it warns.
    core_only: bool = False
    # Aspects whose tools' runs meet nothing on their command line: a compiler flag given to a formatter or analyzer
    # (`clang-format -Werror`) is not the compiler's (#958).
    not_by: frozenset[str] = frozenset()

    @property
    def in_files(self) -> re.Pattern[str] | None:
        return self.pattern or self.runs


def required(
    pattern: Pattern,
    *,
    in_files: bool = True,
    tools: tuple[str, ...] = (),
    cancelled: Callable[[Setting, Facts], str] = _kept,
    noted: Callable[[Setting, Facts], str] = _kept,
    reached_by: tuple[str, ...] = (),
    aspect: str = "",
    core_only: bool = False,
) -> Requirement:
    """A requirement a named pattern matches in CI commands and, if `in_files`, settings files, or a run of `tools`
    meets (see `Requirement` for `cancelled`, `noted`, `reached_by`, `aspect` and `core_only`)."""
    return Requirement(
        name=pattern.name,
        runs=pattern.regex,
        pattern=None if in_files else _NEVER,
        tools=tools,
        aspect=aspect,
        cancelled=cancelled,
        noted=noted,
        reached_by=reached_by,
        core_only=core_only,
    )


_NEVER = re.compile(r"(?!)")


def always(*requirements: Requirement) -> Callable[[Facts, str | None], tuple[Requirement, ...]]:
    """Requirements that do not depend on the project."""
    return lambda _facts, _compiler: requirements


_ASSIGNMENT = re.compile(r"^(?:-D)?[\w:]+=(?P<value>.+)$")


def command_text(command: Command, without: frozenset[int] = frozenset()) -> str:
    """A command as run, with its environment (`RUSTFLAGS=-D warnings cargo build`) and assigned values repeated alone
    (`-DCMAKE_CXX_FLAGS=-Werror` adds `-Werror`), minus the words at positions `without` (see `undone`)."""
    argv = (word for at, word in enumerate(resolved(command)) if at not in without)
    words = (*(f"{name}={value}" for name, value in command.env.items()), *argv)
    values = (match["value"] for word in words if (match := _ASSIGNMENT.match(word)))
    return " ".join((*words, *values))


def _as_written(_path: str, text: str) -> str:
    return text


def requirement_reader(
    name: str,
    files: tuple[str, ...],
    requirements: Iterable[Requirement],
    *,
    code: Callable[[str, str], str] = _as_written,
) -> SettingsReader:
    """A heuristic reader of `files` recording each requirement whose pattern matches as a `Setting` of tool `name`.

    `code` gives the text searched (such as the file without comments)."""
    patterns = [
        (requirement.name, found)
        for requirement in requirements
        if (found := requirement.in_files) and found is not _NEVER
    ]

    def read(path: str, text: str) -> Iterator[Fact]:
        searched = code(path, text)
        for key, pattern in patterns:
            if pattern.search(searched):
                yield Setting(origin=Origin(path=path), tool=name, key=key, value=True, heuristic=True)

    return SettingsReader(name=name, files=files, read=read)


@dataclass(frozen=True, slots=True, kw_only=True)
class Wording:
    """The language-specific words the policy uses to describe a practice's findings.

    `kind` names the requirements ("compiler warning flags", joined by `separator`), `hint` says how to meet them and
    `searched` where they are looked for. `passed` (with `{found}`), `failed` and `question` replace policy sentences
    that would not fit. For an any-one practice, `preference` advises when none of the `preferred` is met."""

    kind: str
    hint: str = ""
    searched: str = "CI configuration"
    separator: str = ", "
    passed: str = ""
    failed: str = ""
    question: str = ""
    preferred: tuple[str, ...] = ()
    preference: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Practice:
    """What a practice asks of `languages`: all its `requirements`, or one with `any_one`.

    Requirements may depend on the facts (C# asks other settings than F#). Settings recorded by the readers it `reads`
    meet them. A practice judged per compiler names the `compilers` CI builds with; one that `forbids` is met when no
    requirement is found."""

    name: str
    languages: frozenset[str]
    requirements: Callable[[Facts, str | None], Sequence[Requirement]]
    words: Wording
    any_one: bool = False
    reads: tuple[str, ...] = ()
    compilers: Callable[[Facts], Sequence[str]] | None = None
    # Settings that must not be found (`-Ounchecked`), rather than settings that must.
    forbids: bool = False
    # Why the practice does not apply (a Go library has no binary to harden); None when it does.
    skipped: Callable[[Facts], str | None] = lambda _facts: None
    # Parts of a requirement asking several settings at once (PHPUnit's failOnWarning, failOnNotice…): when not met,
    # those found are named beside those missing.
    parts: tuple[Requirement, ...] = ()
    # Where a settings-file match reaches, when the build scopes it (Cargo's [lints]).
    scope: Scope = unscoped


def known_practices() -> tuple[Practice, ...]:
    """Every practice defined by a build system, tool or profile module."""
    return known(Practice)


def practices_of(name: str, language: str) -> tuple[Practice, ...]:
    return tuple(practice for practice in known_practices() if practice.name == name and language in practice.languages)


@dataclass(frozen=True, slots=True)
class Texts:
    """Every CI command and reusable step with its matchable text; matches are cached, as many practices repeat them."""

    found: tuple[tuple[Fact, str], ...]
    matched: dict[tuple[str, int, tuple[str, ...]], tuple[Fact, ...]] = field(default_factory=dict)
    # Each distinct text, searched once: a script a matrix runs in every combination repeats its lines.
    texts: dict[str, None] = field(default_factory=dict)

    def matching(self, pattern: re.Pattern[str], hints: tuple[str, ...] = ()) -> tuple[Fact, ...]:
        """The commands and steps whose text `pattern` matches (those holding none of `hints` are not searched)."""
        key = (pattern.pattern, pattern.flags, hints)
        if key not in self.matched:
            if not self.texts:
                self.texts.update(dict.fromkeys(text for _, text in self.found))
            hits = {
                text
                for text in self.texts
                if (not hints or any(hint in text for hint in hints)) and pattern.search(text)
            }
            self.matched[key] = tuple(fact for fact, text in self.found if text in hits)
        return self.matched[key]


def ci_texts(facts: Facts) -> Texts:
    """The texts requirements are matched in: every reusable step, and every command that can fail CI except those
    that run nothing (`echo jscpd`, see `runs_nothing`), check no code (`g++ -Werror /dev/null`, see
    `checks_nothing`), or run only under a requirement the checkout does not settle (their tools' unknowns decide)."""
    commands = (
        found
        for found in facts.of(Command)
        if not runs_nothing(found)
        and not checks_nothing(found, facts)
        and not advisory_of(found)
        and not found.requires
    )
    return facts.shared(
        "ci texts",
        lambda: Texts(
            (*((command, command_text(command, undone(command)[0])) for command in commands), *_steps(facts))
        ),
    )


def unsettled(requirement: Requirement, facts: Facts) -> tuple[str, ...]:
    """What the checkout does not settle about the CI commands meeting `requirement` that `ci_texts` leaves out for
    it (a Cloud Build step runs only if a trigger outside the repository runs it): each `line: requires`."""
    if requirement.runs is None:
        return ()
    found = facts.shared(
        "unsettled ci texts",
        lambda: Texts(
            tuple(
                (command, command_text(command))
                for command in facts.of(Command)
                if command.requires and not advisory_of(command) and not runs_nothing(command)
            )
        ),
    )
    matched = found.matching(requirement.runs, requirement.hints)
    return tuple(dict.fromkeys(f"{fact.line}: {fact.requires}" for fact in matched if isinstance(fact, Command)))


def decided_in_ci(requirement: Requirement, facts: Facts, compiler: str | None) -> bool:
    """Whether what CI runs can decide `requirement`: a command or a tool's run can meet it, or a setting found for it
    is behind a build option, which a configure turns on. Else only the files decide it, and an unread job or
    command hides nothing of it (upstream #778)."""
    return (
        requirement.runs is not None
        or bool(requirement.tools)
        or any(evidence.requires for evidence in requirement.found(facts, compiler))
    )


def not_enforced(command: Command) -> str:
    """Why what `command` meets is not enforced: it can't fail CI (see `advisory_of`), or a later flag undoes an
    earlier one (see `undone`); else ""."""
    return advisory_of(command) or undone(command)[1]


def advisory_texts(facts: Facts) -> Texts:
    """The commands `ci_texts` leaves out because `not_enforced` says why: what only they meet is not enforced
    (upstream #479, #477)."""
    commands = (
        found
        for found in facts.of(Command)
        if not runs_nothing(found) and not checks_nothing(found, facts) and not_enforced(found)
    )
    return facts.shared(
        "advisory ci texts", lambda: Texts(tuple((command, command_text(command)) for command in commands))
    )


def met(practice: Practice, requirement: Requirement, facts: Facts, compiler: str | None) -> tuple[Evidence, ...]:
    """Where a requirement is met anywhere: matching CI commands and steps, tool runs, settings files, and the facts
    `found` picks out (see `met_reaching`)."""
    return met_reaching(practice, requirement, facts, compiler)[0]


def met_reaching(
    practice: Practice, requirement: Requirement, facts: Facts, compiler: str | None, at: Place | None = None
) -> tuple[tuple[Evidence, ...], frozenset[str], frozenset[tuple[str, str]]]:
    """Where a requirement is met, the files at `at` that a target compiles without it (`scopes.unset`), and those
    targets (`scopes.without`, #727): none where CI meets it. `at`: only commands and runs that reach that language's
    files in that unit (ground-truth rule, 2026-12-07: practice checks per unit, by reach), and settings the build
    applies to a target there (2026-12-11, #938)."""
    commands = _ci_commands(requirement, facts, ci_texts(facts), at)
    runs = _ci_runs(requirement, facts, at)
    settings = (
        Evidence(setting.path, reached=practice.scope(setting.path, facts))
        for setting in _meeting(practice.reads, requirement, facts)
        if not requirement.cancelled(setting, facts)
    )
    found = (evidence for evidence in requirement.found(facts, compiler) if _switched_on(evidence, facts))
    scoped = (*settings, *found)
    unset: frozenset[str] = frozenset()
    targets: frozenset[tuple[str, str]] = frozenset()
    if at is not None:
        scoped = applied(scoped, lambda evidence: evidence.reached, at, facts)
        if not commands and not runs:
            unset = unset_by(scoped, lambda evidence: evidence.reached, at, facts, unset_files)
            targets = unset_by(scoped, lambda evidence: evidence.reached, at, facts, without)
    evidence = tuple(dict.fromkeys((*commands, *runs, *(replace(each, reached=None) for each in scoped))))
    return evidence, unset, targets


def _ci_commands(requirement: Requirement, facts: Facts, texts: Texts, at: Place | None) -> tuple[Evidence, ...]:
    """The CI commands and steps among `texts` meeting `requirement`, reaching `at` if given."""
    # Hints only spare searching commands no match can be in.
    matched = (
        texts.matching(requirement.runs, requirement.hints)  # pragma: no mutate (hints narrow the search only)
        if requirement.runs is not None
        else ()
    )
    # A tool run that checks nothing (eslint ignoring every file) meets nothing, nor a command `not_by` claims.
    inert = {(run.origin, run.job) for run in facts.of(InertRun) if run.tool in requirement.tools}
    return tuple(
        Evidence(f"CI ({fact.origin.path})")
        for fact in matched
        if (
            not isinstance(fact, Command)
            or ((fact.origin, fact.job) not in inert and not _theirs(fact, requirement, facts))
        )
        and (at is None or _command_reaches(fact, requirement, at, facts))
    )


def _theirs(command: Command, requirement: Requirement, facts: Facts) -> bool:
    """Whether `command` runs a tool providing an aspect `requirement.not_by` names (`clang-format-18`,
    `run-clang-tidy`): the flags on it are that tool's. A build that configures one (`cmake
    -DCMAKE_C_CLANG_TIDY=clang-tidy`) and the command a launcher such as scan-build runs keep their own."""
    if not requirement.not_by:  # pragma: no mutate (only spares claiming every command)
        return False
    name = program(resolved(command))
    return any(
        tool.name.split()[0] in name and requirement.not_by & run.provides.keys()
        for tool in known_tools()
        if (run := tool.claims(command, facts)) is not None
    )


def _ci_runs(requirement: Requirement, facts: Facts, at: Place | None) -> tuple[Evidence, ...]:
    """The tool runs meeting `requirement`: providing what it asks of them, gating, in full, and reaching `at` if
    given."""
    return tuple(
        Evidence(f"CI ({run.origin.path})")
        for run in facts.of(ToolRun)
        if run.tool in requirement.tools
        and (not requirement.aspect or requirement.aspect in run.provides)
        and not run.advisory
        and not _partly(requirement, run, facts)
        and not requirement.undone(run, facts)
        and (at is None or run_reaches(run, at, facts))
    )


def _unset(evidence: Evidence, facts: Facts) -> tuple[str, ...]:
    """The CMake definitions that would put `evidence` in a CI build: one for each build option it is behind that
    holds in none. An option (`_cmake_options`) holds where a CI configure sets it so, or by its default where none
    sets it (docs/rules.md: a gate is a run before merge). Other switches stay as before."""
    # The keys only name what is kept for the next evidence: another key changes nothing found.
    options = facts.shared("cmake options", lambda: _cmake_options(facts))  # pragma: no mutate
    # As above: the key changes nothing found.
    configured = facts.shared("ci cmake definitions", lambda: _ci_definitions(facts))  # pragma: no mutate
    unset = []
    for switch in sorted(evidence.requires):
        name = switch.removeprefix(NOT)
        if name not in options:
            continue
        values = configured.get(name) or {options[name]}
        if not any(value is not (switch != name) for value in values):
            unset.append(f"-D{name}={'ON' if switch == name else 'OFF'}")
    return tuple(unset)


def _switched_on(evidence: Evidence, facts: Facts) -> bool:
    """Whether the build options `evidence` is behind hold in some CI build (see `_unset`)."""
    return not _unset(evidence, facts)


def switched_off(
    requirement: Requirement, facts: Facts, compiler: str | None
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Where a setting found for `requirement` is in no CI build, each place with the definitions that would build
    it (see `_unset`; upstream #772)."""
    found = ((evidence.where, _unset(evidence, facts)) for evidence in requirement.found(facts, compiler))
    return tuple(dict.fromkeys(place for place in found if place[1]))


def _cmake_options(facts: Facts) -> dict[str, bool]:
    """Each CMake switch, by name, with whether its default is on: an `option()`, and a cache variable whose default
    is a true or false constant (`set(X OFF CACHE BOOL "")`, #996). One given several defaults (one per platform) is
    on if any is."""
    from emptyproof.build_systems.cmake.conditions import constant  # the build systems read this module
    from emptyproof.facts.build import BuildSetting

    found: dict[str, bool] = {}
    for setting in facts.of(BuildSetting):
        if setting.build_system == "CMake" and setting.default:
            on = constant(setting.value)
            if setting.origin.at == ("option",) or on is not None:
                found[setting.name] = found.get(setting.name) or bool(on)
    return found


def _ci_definitions(facts: Facts) -> dict[str, set[bool]]:
    """The values CI's cmake configures give variables with `-D`, by name: on, off, or both across commands."""
    from emptyproof.build_systems.cmake.build import cmake_configures, definitions
    from emptyproof.build_systems.cmake.conditions import constant

    found: dict[str, set[bool]] = {}
    for command in facts.of(Command):
        argv = resolved(command)
        if cmake_configures(argv):
            for name, value in definitions(argv).items():
                found.setdefault(name, set()).add(constant(value) is not False)
    return found


def _command_reaches(fact: Fact, requirement: Requirement, at: Place, facts: Facts) -> bool:
    """Whether a matched command meets `requirement` at `at`: one of its runs of the `reached_by` tools reaches it; a
    command with no such run meets it wherever it is, as before, unless such a run of it checks nothing
    (`cargo miri test -p serde`, a dependency's tests: #902)."""
    if not isinstance(fact, Command):
        return True
    key = (fact.origin, fact.job)
    runs = [run for run in _runs_by_command(facts).get(key, ()) if run.tool in requirement.reached_by]
    if runs:
        return any(run_reaches(run, at, facts) for run in runs)
    return not any((run.origin, run.job) == key and run.tool in requirement.reached_by for run in facts.of(InertRun))


def _runs_by_command(facts: Facts) -> dict[tuple[Origin, str], tuple[ToolRun, ...]]:
    def build() -> dict[tuple[Origin, str], tuple[ToolRun, ...]]:
        found: dict[tuple[Origin, str], list[ToolRun]] = {}
        for run in facts.of(ToolRun):
            found.setdefault((run.origin, run.job), []).append(run)
        return {key: tuple(runs) for key, runs in found.items()}

    return facts.shared("tool runs by command", build)


def run_reaches(run: ToolRun, at: Place, facts: Facts) -> bool:
    """Whether `run` reaches some of the language's files in the unit; with none there, whether it covers the unit."""
    from emptyproof.facts.structure import Unit  # structure imports the ecosystems, which import this

    _language, unit = at
    # Without units, `owner` makes the root the one.
    if not run.covers(unit, tuple(found.directory for found in facts.of(Unit))):
        return False
    files = own_sources(facts).get(at)
    return not files or any(run.reaches(path) for path in files)


def _meeting(reads: tuple[str, ...], requirement: Requirement, facts: Facts) -> Iterator[Setting]:
    """The settings the readers `reads` recorded under the requirement's name (see `requirement_reader`)."""
    return (setting for setting in facts.of(Setting) if setting.tool in reads and setting.key == requirement.name)


def notes(practice: Practice, requirement: Requirement, facts: Facts) -> tuple[str, ...]:
    """What narrows each uncancelled settings-file match of `requirement` (see `Requirement.noted`), prefixed with its
    name."""
    found = (
        why
        for setting in _meeting(practice.reads, requirement, facts)
        if not requirement.cancelled(setting, facts) and (why := requirement.noted(setting, facts))
    )
    return tuple(dict.fromkeys(f"{requirement.name}: {why}" for why in found))


def advised(requirement: Requirement, facts: Facts, reads: tuple[str, ...] = (), at: Place | None = None) -> str:
    """Why a requirement is met only where CI can't fail (`|| true`, see `advisory_of`), only in cancelled settings
    (see `Requirement.cancelled`), or only by runs that fail on new findings; else "". A tool's run counts at `at`
    (None: anywhere) only if it reaches it: a local script is not named for code it would not check (upstream #751).
    """
    if requirement.runs is not None:
        matched = advisory_texts(facts).matching(requirement.runs, requirement.hints)
        if found := next((fact for fact in matched if isinstance(fact, Command)), None):
            return not_enforced(found)
    cancelled = (
        why for setting in _meeting(reads, requirement, facts) if (why := requirement.cancelled(setting, facts))
    )
    runs = (
        run.advisory or _partly(requirement, run, facts)
        for run in facts.of(ToolRun)
        if run.tool in requirement.tools
        and (run.advisory or _partly(requirement, run, facts))
        and (at is None or run_reaches(run, at, facts))
    )
    return next(chain(cancelled, runs), "")


def _partly(requirement: Requirement, run: ToolRun, facts: Facts) -> str:
    """Why `run` meets `requirement` only in part: every finding must fail, but the run fails on new ones only."""
    return new_findings_only(run, facts) if requirement.every_finding else ""


def new_findings_only(run: ToolRun, facts: Facts) -> str:
    """Why `run` fails only on findings a change adds: its action is listed in policy/inert_commands.toml's
    `new_findings_only` (Differential ShellCheck, upstream #487); else ""."""
    table = policy_tables.load("inert_commands")["new_findings_only"]
    steps = (step for step in facts.of(ActionStep) if (step.origin, step.job) == (run.origin, run.job))
    names = (str(table[name]) for step in steps if (name := action_repository(step.uses)) in table)
    return next((f"{NEW_FINDINGS_ONLY} ({found})" for found in names), "")


def _steps(facts: Facts) -> Iterator[tuple[ActionStep, str]]:
    """Each reusable step CI uses, as `uses: owner/repo@ref` and its inputs, one per line."""
    for step in facts.of(ActionStep):
        yield step, "\n".join((f"uses: {step.uses}", *(f"{name}: {value}" for name, value in step.inputs.items())))


def handled(name: str) -> Callable[[], frozenset[str]]:
    """The languages some practice called `name` asks something of."""
    return lambda: frozenset().union(*(practice.languages for practice in known_practices() if practice.name == name))


def without_program(tool: str, none_built: str) -> Callable[[Facts], str | None]:
    """A practice's `skipped`: why it is not asked when no `tool` setting finds a program built, since a library has no
    binary (#913); None when one is."""

    def skipped(facts: Facts) -> str | None:
        return None if facts.where(Setting, tool=tool) else f"{none_built}; a library has no binary"

    return skipped


__all__ = [
    "Evidence",
    "Practice",
    "PracticeName",
    "Requirement",
    "Wording",
    "advisory_texts",
    "always",
    "ci_texts",
    "command_text",
    "decided_in_ci",
    "handled",
    "kept_defaults",
    "known_practices",
    "met",
    "met_reaching",
    "new_findings_only",
    "notes",
    "practices_of",
    "required",
    "requirement_reader",
    "switched_off",
    "unsettled",
    "without_program",
]
