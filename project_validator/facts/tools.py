"""Tools and their runs: one model for every practice's tools (coverage, linters, formatters, analysers, auditors).

A `Tool` lists its languages and, per aspect (`coverage`, `format`…), the levels it can provide and how to ask for
each. It claims the commands that run it; each claimed command becomes a `ToolRun` fact with the settings it read. A
setting counts only when CI runs the tool that reads it.
"""

from __future__ import annotations

import functools
import itertools
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from project_validator import policy_tables
from project_validator.components import component_cache, known
from project_validator.core import Detail
from project_validator.facts import (
    DERIVED,
    NOTHING,
    Command,
    ConfigurationFile,
    Fact,
    Facts,
    Origin,
    Setting,
    Unknown,
    resolved,
)
from project_validator.facts.arguments import (
    COMPILERS,
    before_separator,
    given_options,
    has_option,
    lists_options,
    option_reason,
    option_values,
    positional,
    program,
    program_names,
    starts_with,
    takes_value,
)
from project_validator.facts.exit_status import AFTER_MERGE, ON_LABEL
from project_validator.facts.file_lists import Listed, listed, substituted
from project_validator.facts.paths import directory_of, joined
from project_validator.facts.shell import ShellSyntaxError, file_operands, written_paths
from project_validator.text import braces

if TYPE_CHECKING:
    from project_validator.facts.scopes import Reached  # scopes reads `owner` and `within` from here
    from project_validator.facts.testing import NoTestSelected  # testing reads tools

type Levels = frozenset[str]

type Scope = Callable[[str, Facts], Reached | None]
"""The build targets a setting in a file reaches, when the build scopes it (see `scopes`); None: everywhere."""


def unscoped(_path: str, _facts: Facts) -> Reached | None:
    return None


@dataclass(frozen=True, slots=True)
class Only:
    """The only languages a run analyses, as the run names them (CodeQL's `languages`; upstream #733)."""

    languages: frozenset[str]
    # What names them.
    why: str
    # Whether the tool's other languages are unknown (a name the files do not settle), not left out.
    unknown: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Run:
    """What one run of a tool provides (aspect -> levels), and the settings files it read to decide."""

    provides: Mapping[str, Levels]
    read: tuple[str, ...] = ()
    # Guessed from unparsed text (a compiler flag somewhere in a CMake file).
    heuristic: bool = False
    # Why the run never fails the pipeline, for a tool that only reports (scan-build without --status-bugs)
    # (upstream #282).
    advisory: str = ""
    # Why the command checks nothing (a Maven goal of an undeclared plugin): it becomes an `InertRun` (upstream #476).
    inert: str = ""
    # Why its threshold gates nothing (`--fail-under=0`): in place but not enforced (upstream #477).
    ungated: str = ""
    # The paths it reaches, when its configuration or its kind says rather than its command line (vitest's
    # typecheck.include; a test calling all_critic_ok, which reads lib/).
    paths: tuple[str, ...] = ()
    # Why some of what it provides is not known (a setting behind a guard CI may or may not meet): it becomes an
    # `Unknown` beside what is known (#589).
    unsettled: str = ""
    # The build targets it runs on, when build settings run it (CMake's `CMAKE_CXX_CLANG_TIDY`); None: all.
    reached: Reached | None = None
    # Why the fixes it makes do not land in the change, where a step of its job is there to commit them (see
    # `project_validator.facts.formatting.changes_kept`).
    unlanded: str = ""
    # The only languages it analyses, where the run names them; None: all the tool reads.
    only: Only | None = None
    # Whether its command names the rules it runs (`clang-tidy -checks=…`): the tool then needs no defining file
    # (upstream #780).
    names_rules: bool = False


type Claim = Callable[[Command, Facts], Run | None]


def either(*claims: Claim) -> Claim:
    """The run from the first of `claims` that claims a command."""

    def claims_any(command: Command, facts: Facts) -> Run | None:
        return next((run for claim in claims if (run := claim(command, facts)) is not None), None)

    return claims_any


# The start of an inert run's reason when the tool's own settings leave it nothing to check.
BY_SETTINGS = "its settings "


def by_settings(why: str) -> bool:
    """Whether an inert run's reason is the tool's own settings leaving it nothing to check (upstream #477)."""
    return why.startswith(BY_SETTINGS)


def unless_off(claim: Claim, off: Callable[[Command, Facts], str]) -> Claim:
    """`claim`, made inert when `off` says the settings turn every rule off (`disable = true`) (upstream #477)."""

    def claims(command: Command, facts: Facts) -> Run | None:
        run = claim(command, facts)
        why = off(command, facts) if run is not None else ""
        return replace(run, inert=why) if run is not None and why else run

    return claims


def setting_off(tool: str, key: str, off: object) -> Callable[[Command, Facts], str]:
    """Why `tool` is off: its `key` is `off` in its settings where the command runs or at the root; else ""."""

    def why(command: Command, facts: Facts) -> str:
        for setting in settings_read(tool, command, facts):
            if setting.key == key and str(setting.value).lower() == str(off).lower():
                return Detail.at(f"{BY_SETTINGS}turn it off: {setting.path} {key} = {setting.value}", setting.origin)
        return ""

    return why


def settings_read(tool: str, command: Command, facts: Facts) -> tuple[Setting, ...]:
    """The settings of `tool` in the files it reads where `command` runs, or at the project's root."""
    paths = {".", joined(command.directory, ".")}
    return tuple(setting for setting in facts.settings(tool) if directory_of(setting.path) in paths)


@dataclass(frozen=True, slots=True, kw_only=True)
class Definition:
    """Where a project defines how a tool provides an aspect (its formatting rules, its lint rules).

    `found` returns the defining files; a tool with a `default` provides the aspect without one.
    """

    found: Callable[[Facts], Iterable[str]]
    default: bool = True
    # What defines it, for findings (`Test functions in *_test.go files`).
    describe: str = ""
    # The kinds of file that define it, when `describe` joins several, so what tools share is said once.
    kinds: tuple[str, ...] = ()
    # Whether a separate test unit's definition (`tests/App.Tests`) counts for every unit.
    from_test_units: bool = False
    # (file, what it is) for definitions that define nothing (a CTest test that runs `true`) (upstream #480).
    placeholders: Callable[[Facts], Iterable[tuple[str, str]]] = lambda _facts: ()
    # Where a defining file applies, when the build scopes it (Cargo's `[lints.clippy]`); else by its path.
    scope: Scope = unscoped
    # Whether it counts only where the tool itself runs: no other tool runs these files (type tests).
    own_runs: bool = False


def defined_by(
    *,
    files: Iterable[str] = (),
    named: Iterable[str] = (),
    settings: Iterable[str] = (),
    default: bool = True,
    scope: Scope = unscoped,
) -> Definition:
    """Defined by files of the readers `files`, files `named` so (even empty), or settings of the tools `settings`;
    those the build scopes count where it applies them (`scope`)."""
    readers, names, tools = frozenset(files), frozenset(named), frozenset(settings)

    def found(facts: Facts) -> Iterator[str]:
        for fact in facts.of(ConfigurationFile):
            if fact.reader in readers or PurePosixPath(fact.path).name in names:
                yield fact.path
        yield from (setting.path for setting in facts.of(Setting) if setting.tool in tools)

    return Definition(found=found, default=default, scope=scope)


@dataclass(frozen=True, slots=True, kw_only=True)
class Tool:
    """A tool and what it can do.

    `can` maps each aspect to its levels and how to ask for each; `claims` returns the run a command is, or None;
    `reads` names the tools whose settings it reads (unreadable ones make its answers unknown).
    """

    name: str
    languages: frozenset[str]
    can: Mapping[str, Mapping[str, str]] = NOTHING
    claims: Claim
    reads: tuple[str, ...] = ()
    definitions: Mapping[str, Definition] = NOTHING
    # Aspects for which the tool is needed even when others run, as it finds what they miss (clang-tidy, cppcheck).
    required: frozenset[str] = frozenset()

    def defined(self, aspect: str, facts: Facts) -> tuple[str, ...]:
        """The files that define how the tool provides `aspect`."""
        definition = self.definitions.get(aspect)
        return () if definition is None else tuple(dict.fromkeys(definition.found(facts)))

    def needs_definition(self, aspect: str) -> bool:
        definition = self.definitions.get(aspect)
        return definition is not None and not definition.default


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolRun(Fact):
    """A tool CI runs, in one job: what it provides there, for which languages and in which directories."""

    job: str
    tool: str
    languages: frozenset[str]
    provides: Mapping[str, Levels] = NOTHING
    # Directories relative to the project ("." for its root) whose code the run covers.
    scope: tuple[str, ...] = (".",)
    read: tuple[str, ...] = ()
    via: tuple[Origin, ...] = ()
    heuristic: bool = False
    # Why the run cannot fail the pipeline (see `Command.advisory`): it gates nothing.
    advisory: str = ""
    # Paths (folders, files, globs) its command names, the only ones it reaches; empty means all of its scope.
    paths: tuple[str, ...] = ()
    # Why what it reaches is unknown (its files are a variable, or an unfollowed listing).
    unread: str = ""
    # What its settings exclude and include (see `Scoping`), as (settings file's directory, pattern, how it matches).
    excluded: tuple[tuple[str, str, str], ...] = ()
    included: tuple[tuple[str, str, str], ...] = ()
    # Why a threshold it is given gates nothing (see `Run.ungated`).
    ungated: str = ""
    # Nested modules it stops at (`go test ./...` in the root does not enter `tools/go.mod`'s module).
    stops: tuple[str, ...] = ()
    # See `Run.reached`.
    reached: Reached | None = None
    # See `Run.unlanded`.
    unlanded: str = ""
    # See `Run.names_rules`.
    names_rules: bool = False
    # The files of the unit asked about that no target running it compiles (`scopes.missed`):
    # set per question by `runs_of`, so not recorded or compared, as a derived field.
    unset: frozenset[str] = field(default=frozenset(), repr=False, compare=False, metadata=DERIVED)

    def reaches(self, path: str) -> bool:
        """Whether the run reaches project file `path`, given the paths its command names and its settings."""
        if path in self.unset:
            return False
        named = not self.paths or any(within(path, found) or globbed(path, found) for found in self.paths)
        if not named or any(within(path, stop) for stop in self.stops):
            return False
        if any(pattern_matches(path, *found) for found in self.excluded):
            return False
        return not self.included or any(pattern_matches(path, *found) for found in self.included)

    def covers(self, unit: str, units: Iterable[str] = (".",)) -> bool:
        """Whether the run covers the code of `unit`: the units at or below its directory, and the unit that owns it.

        A run in the root unit's `src/` covers the root unit; a run in a workspace member covers only that member.
        """
        units = tuple(units)
        if any(within(unit, stop) for stop in self.stops):
            return False
        if self.paths and not self.unread:
            # A run naming what it checks (`mvn -pl person-service`, `pytest tests/a`) covers only their units.
            return any(within(unit, path) or unit == owner(path, units) for path in self.paths)
        return any(within(unit, scope) or unit == owner(scope, units) for scope in self.scope)


@dataclass(frozen=True, slots=True, kw_only=True)
class InertRun(Fact):
    """A command in CI that names a tool but checks no code with it, such as `mypy --help` (upstream #476)."""

    job: str
    tool: str
    languages: frozenset[str]
    reason: str


@functools.cache
def pathed() -> frozenset[str]:
    """The aspects whose runs check the files they are given, so the paths they name are the code checked."""
    from project_validator.facts.analysis import ANALYSIS, TYPE_CHECK
    from project_validator.facts.formatting import FORMAT

    return frozenset({FORMAT, ANALYSIS, TYPE_CHECK})


@functools.cache
def _corpus_given() -> frozenset[str]:
    """The aspects whose runs' plain words are inputs, never code: a fuzzer's corpus directories (#557)."""
    from project_validator.facts.fuzzing import FUZZ

    return frozenset({FUZZ})


@functools.cache
def tested() -> frozenset[str]:
    """The aspects of a run of tests (tests and coverage), whose paths are what it runs (upstream #476)."""
    from project_validator.facts.coverage import COVERAGE
    from project_validator.facts.testing import TEST

    return frozenset({TEST, COVERAGE})


def _own_program(tool: Tool, command: Command) -> bool:
    """Whether `command` runs `tool` directly (`ruff check`), so its arguments are paths, not build tasks."""
    return program(resolved(command)).lower() == tool.name.split()[0].lower()


def _missed(tool: Tool, command: Command, run: Run, named: Listed) -> str:
    """Why a `pathed` run checks nothing: no path it names holds its languages' files; else "".

    Only a tool run as its own program is judged.
    """
    if named.paths or named.unread or not named.missed or not set(run.provides) <= pathed():
        return ""
    if not _own_program(tool, command):
        return ""
    return f"no file of the project's code is among the paths it names: {', '.join(named.missed)}"


def _unmade(tool: Tool, command: Command, run: Run, sources: _Sources) -> str | Unknown:
    """Why a run of tests checks nothing (see `_Sources.unmade`); unknown when that can't be known; else "".

    A launcher (`python -m pytest`) or a tool riding on the runner (`pytest --cov`) is judged by the runner's paths
    (upstream #575).
    """
    if not set(run.provides) <= tested():
        return ""
    return sources.unmade(command, tool)


@functools.cache
def _inert_options() -> tuple[Mapping[str, str], tuple[tuple[tuple[str, ...], Mapping[str, str]], ...]]:
    """Options that make any tool, or one program, check nothing, each with why (policy/inert_commands.toml)."""
    table = policy_tables.load("inert_commands")
    return table["options"], tuple((tuple(found["program"]), found["options"]) for found in table["programs"])


def advisory_of(command: Command) -> str:
    """Why `command` can't fail CI: its exit status is ignored, or a flag like `--exit-zero` is given; else "".

    Such a command runs but enforces nothing (upstream #477, #479).
    """
    if command.advisory:
        return command.advisory
    argv = resolved(command)
    for found in policy_tables.load("inert_commands")["never_fails"]:
        if starts_with(argv, tuple(found["program"])) is not None:
            flags = set(given_options(argv))
            if never := next((str(option) for option in found["options"] if option in flags), None):
                return never
    return reports_only(argv)


def reports_only(argv: tuple[str, ...]) -> str:
    """Why a program that fails on findings only with an option given (`valgrind --error-exitcode`) only reports
    without it; else "" (policy/inert_commands.toml's `fails_only_with`)."""
    names = {flag.partition("=")[0] for flag in given_options(argv)}
    for found in policy_tables.load("inert_commands")["fails_only_with"]:
        if starts_with(argv, tuple(found["program"])) is not None and not names & set(found["options"]):
            return str(found["why"])
    return ""


# A setting given on a command line: (word positions, text as written, setting, state).
type _Given = tuple[tuple[int, ...], str, str, str]


def undone(command: Command) -> tuple[frozenset[int], str]:
    """Positions of words a later word overrides (`-D warnings` then `-A warnings`), and why (upstream #477).

    The rules are policy/inert_commands.toml's `later_flag_wins`. Empty and "" when nothing is undone.
    """
    argv = resolved(command)
    for found in policy_tables.load("inert_commands")["later_flag_wins"]:
        if starts_with(argv, tuple(found["program"])) is not None:
            return _undoing(tuple(_settings_given(argv, found.get("levels", {}), found.get("flags", {}))))
    return frozenset(), ""


def _undoing(given: tuple[_Given, ...]) -> tuple[frozenset[int], str]:
    """Positions of the settings in `given` that a later one overrides, and why."""
    positions: set[int] = set()
    why: list[str] = []
    for index, (at, written, setting, state) in enumerate(given):
        later = next((found for found in given[index + 1 :] if found[2] == setting and found[3] != state), None)
        if later is not None:
            positions.update(at)
            why.append(f"{later[1]}, later on its line, undoes {written}")
    return frozenset(positions), "; ".join(why)


def _settings_given(
    argv: tuple[str, ...], levels: Mapping[str, str], flags: Mapping[str, list[str]]
) -> Iterator[_Given]:
    """Each setting a word of `argv` gives (with the next word, for a level option)."""
    for at, word in enumerate(argv):
        name, equals, value = word.partition("=")
        if word in flags:
            yield (at,), word, flags[word][0], flags[word][1]
        elif word in levels and at + 1 < len(argv):
            yield (at, at + 1), f"{word} {argv[at + 1]}", argv[at + 1], levels[word]
        elif equals and name in levels:
            yield (at,), word, value, levels[name]
        elif not word.startswith("--") and word[:2] in levels and len(word) > 2:
            yield (at,), word, word[2:], levels[word[:2]]


def runs_nothing(command: Command) -> bool:
    """Whether `command` only prints its words or ignores them (`echo jscpd`), so no tool it names runs."""
    table = policy_tables.load("inert_commands")
    return program(resolved(command)) in {*table["programs_that_do_nothing"], *table["programs_that_only_fail"]}


# A program installed under its version (`clang-tidy-22`, `clang++-18.1`) is the program.
_VERSION_SUFFIX = re.compile(r"-\d+(?:\.\d+)*$")


def _inert(command: Command) -> str:
    """Why `command` checks no code, else "": an option before `--` only prints information or a plan.

    See policy/inert_commands.toml.
    """
    every, programs = _inert_options()
    found = dict(every)
    argv = resolved(command)
    named = (_VERSION_SUFFIX.sub("", program(argv)), *argv[1:])
    for program_, options in programs:
        if starts_with(named, program_) is not None:
            found.update(options)
    return option_reason(command.words, found) or _every_rule_off(argv)


def _every_rule_off(argv: tuple[str, ...]) -> str:
    """Why a command checks nothing: its options turn every rule off (`pylint --disable=all`), none back on; else ""."""
    for found in policy_tables.load("inert_commands")["every_rule_off"]:
        if starts_with(argv, tuple(found["program"])) is None or has_option(argv, *found["unless"]):
            continue
        values = option_values(argv, *found["options"])
        if off := next((value for value in values if found["value"] in value.split(",")), None):
            return f"{found['why']} ({found['options'][0]}={off})"
    return ""


# How a settings pattern matches a path: GLOB matches the path, a folder above it, or any one name (ruff's `build`);
# ANCHORED is a glob anchored at the settings file (tsconfig); REGEX matches the path (mypy); FOLDER_REGEX matches a
# folder above it (golangci-lint's `exclude-dirs`).
GLOB, ANCHORED, REGEX, FOLDER_REGEX = "glob", "anchored", "regex", "folder regex"


def globbed(path: str, pattern: str) -> bool:
    """Whether a glob matches `path` like a shell's globstar: `**/` also matches zero folders, unlike `fnmatch`; a brace
    group is its alternatives (`*.{js,mjs}`)."""
    return any(_globbed(path, alternative) for alternative in braces(pattern))


def _globbed(path: str, pattern: str) -> bool:
    return fnmatchcase(path, pattern) or ("**/" in pattern and fnmatchcase(path, pattern.replace("**/", "")))


def pattern_matches(path: str, base: str, pattern: str, how: str) -> bool:
    """Whether a settings pattern from a file in `base` matches project file `path` (see `GLOB`)."""
    if base not in (".", "") and not within(path, base):
        return False
    relative = str(PurePosixPath(path).relative_to(base)) if base not in (".", "") else path
    if how == REGEX:
        return re.search(pattern, relative) is not None
    parts = PurePosixPath(relative).parts
    prefixes = ["/".join(parts[: end + 1]) for end in range(len(parts))]
    if how == FOLDER_REGEX:
        return any(re.search(pattern, folder) for folder in prefixes[:-1])
    pattern = pattern.removeprefix("./").rstrip("/")
    if pattern in ("", "."):
        return True  # the settings file's own folder (tsconfig's `"include": ["."]`)
    names = parts if how == GLOB else ()
    return any(globbed(found, pattern) for found in (*prefixes, *names))


@dataclass(frozen=True, slots=True, kw_only=True)
class Scoping:
    """Which settings keys exclude or include paths for `tools`, and how they match (upstream #333).

    `settings` is a settings reader's name; patterns are relative to the settings file.
    """

    tools: tuple[str, ...]
    settings: str
    excludes: tuple[str, ...] = ()
    includes: tuple[str, ...] = ()
    how: str = GLOB
    # Command-line options whose values exclude paths, relative to where it runs (ruff's `--exclude`).
    options: tuple[str, ...] = ()
    # The tool reads one settings file, the nearest at or above where it runs (tsc, mypy), not every nested one (ruff).
    single: bool = False
    # Options naming the settings file or its folder instead (`pyright -p web`), relative to where it runs.
    config_options: tuple[str, ...] = ()
    # The settings in effect for a run of a tool that picks its one settings file by its own rule (tsc: its project
    # file's, with what that file inherits), each with the folder its patterns are relative to: no other setting is
    # read for the run.
    read: Callable[[Command, Facts], Iterable[tuple[str, Setting]]] | None = None
    # Command-line options whose values include paths, like `includes` (coverage.py's `--source`); a name ending in
    # `=` is read only in that form (`--cov=pkg`: a bare `--cov` may be followed by a test path).
    include_options: tuple[str, ...] = ()
    # Values are Python packages or folders (coverage.py's `source`): dots are folders.
    packages: bool = False


def _patterns(value: object, *, regex: bool) -> tuple[str, ...]:
    """A setting's patterns: a list, or a string (comma-separated, unless it is a regular expression)."""
    if isinstance(value, str):
        return (value,) if regex else tuple(part.strip() for part in value.split(",") if part.strip())
    return tuple(str(item) for item in value) if isinstance(value, tuple | list) else ()


type _Patterns = tuple[tuple[str, str, str], ...]


@dataclass(frozen=True, slots=True)
class _Set:
    """What one setting excludes or includes, and the line that says so (`path key: patterns`)."""

    base: str
    excludes: bool
    patterns: _Patterns
    said: tuple[str, ...]


def _set_by(scoping: Scoping, settings: Iterable[tuple[str, Setting]]) -> Iterator[_Set]:
    """What each of `settings` excludes or includes, of those `scoping` reads; each comes with the folder its
    patterns are relative to."""
    for base, setting in settings:
        if setting.key not in (*scoping.excludes, *scoping.includes):
            continue
        patterns = _patterns(setting.value, regex=scoping.how == REGEX)
        found = tuple((base, _package(pattern) if scoping.packages else pattern, scoping.how) for pattern in patterns)
        line = (Detail.at(f"{setting.path} {setting.key}: {', '.join(patterns)}", setting.origin),) if found else ()
        yield _Set(base, setting.key in scoping.excludes, found, line)


@dataclass(frozen=True, slots=True)
class _Scope:
    """What a tool's settings exclude and include, and the settings that say so (`path key: patterns`)."""

    excluded: _Patterns = ()
    included: _Patterns = ()
    said: tuple[str, ...] = ()
    # What the settings files of a tool that reads one of them set (`Scoping.single`): one folder's apply (see `at`).
    single: tuple[_Set, ...] = ()

    def at(self, directory: str, read: tuple[_Set, ...] | None = None) -> _Scope:
        """The scope of a run in `directory`: every pattern, but of one-file tools only `read`, the settings in effect
        by the tool's own rule (`Scoping.read`), else those of the nearest folder's files."""
        return self.with_(self._nearest(directory) if read is None else read)

    def with_(self, read: Iterable[_Set]) -> _Scope:
        read = tuple(read)
        return _Scope(
            (*self.excluded, *(pattern for found in read if found.excludes for pattern in found.patterns)),
            (*self.included, *(pattern for found in read if not found.excludes for pattern in found.patterns)),
            (*self.said, *(line for found in read for line in found.said)),
            self.single,
        )

    def _nearest(self, directory: str) -> tuple[_Set, ...]:
        bases = {found.base for found in self.single if within(directory, found.base)}
        nearest = max(bases, key=lambda base: len(PurePosixPath(base).parts), default=None)
        return tuple(found for found in self.single if found.base == nearest)


def _scoped(tool: str, facts: Facts) -> _Scope:
    """What the settings of `tool` exclude and include (see `Scoping`), but for those a run reads by the tool's own
    rule (`_read_alone`)."""
    found: dict[bool, list[_Set]] = {False: [], True: []}
    for scoping in known(Scoping):
        if tool in scoping.tools and scoping.read is None:
            settings = facts.where(Setting, tool=scoping.settings)
            found[scoping.single] += _set_by(scoping, ((directory_of(each.path), each) for each in settings))
    scope = _Scope(single=tuple(found[True])).with_(found[False])
    off = _switched_off(tool, facts)
    return replace(scope, excluded=(*scope.excluded, *off.excluded), said=(*scope.said, *off.said))


def _switched_off(tool: str, facts: Facts) -> _Scope:
    """The paths `tool`'s settings switch every rule off for: out of its reach, as an exclusion's (docs/rules.md
    section 7)."""
    from project_validator.facts.suppressions import Disabled

    found = [off for off in facts.where(Disabled, tool=tool) if off.excludes]
    return _Scope(
        excluded=tuple((off.base, off.glob, GLOB) for off in found),
        said=tuple(Detail.at(f"{off.origin.path}: every rule off for {off.glob}", off.origin) for off in found),
    )


def _read_alone(tool: str, command: Command, facts: Facts) -> tuple[_Set, ...] | None:
    """What the settings `command`'s run of `tool` reads by the tool's own rule set (`Scoping.read`), if it has one."""
    for scoping in known(Scoping):
        if tool in scoping.tools and scoping.read is not None:
            return tuple(_set_by(scoping, scoping.read(command, facts)))
    return None


def _settings_directory(tool: str, command: Command) -> str:
    """Where `command`'s run of `tool` finds its one settings file: a folder an option names, or where it runs."""
    base = command.directory or "."
    for scoping in known(Scoping):
        if tool in scoping.tools:
            for option in scoping.config_options:
                for value in option_values(resolved(command), option):
                    named = PurePosixPath(base, value.removeprefix("./"))
                    folder = named.parent if named.suffix == ".json" else named
                    return str(PurePosixPath(*folder.parts)) if folder.parts and str(folder) != "." else "."
    return base


def _package(value: str) -> str:
    """A Python package name as its folder (`a.b` as `a/b`); a path stays a path."""
    return value if "/" in value or value.endswith(".py") else value.replace(".", "/")


def _option_values(command: Command, option: str) -> list[str]:
    argv = resolved(command)
    if option.endswith("="):
        return [word.removeprefix(option) for word in argv[1:] if word.startswith(option) and word != option]
    return option_values(argv, option)


def _excluded_by_options(tool: str, command: Command) -> _Scope:
    """What the options of `command` exclude from, and include in, its run of `tool` (see `Scoping.options`)."""
    base = command.directory or "."
    lists: dict[bool, list[tuple[str, str, str]]] = {True: [], False: []}
    said: list[str] = []
    for scoping in known(Scoping):
        if tool not in scoping.tools:
            continue
        for excludes, options in ((True, scoping.options), (False, scoping.include_options)):
            for option in options:
                for value in _option_values(command, option):
                    patterns = _patterns(value, regex=scoping.how == REGEX)
                    lists[excludes] += [
                        (base, _package(pattern) if scoping.packages else pattern, scoping.how) for pattern in patterns
                    ]
                    said += [f"{option.rstrip('=')} {value}"]
    return _Scope(tuple(lists[True]), tuple(lists[False]), tuple(said))


def owner(directory: str, units: Iterable[str]) -> str:
    """The deepest of `units` that contains `directory` ("." when none does); cached, as monorepos ask often."""
    return _owner(directory, units if isinstance(units, tuple) else tuple(units))


@functools.lru_cache(maxsize=65536)
def _owner(directory: str, units: tuple[str, ...]) -> str:
    return max(
        (unit for unit in units if within(directory, unit)), key=lambda unit: (unit != ".", len(unit)), default="."
    )


def within(path: str, directory: str) -> bool:
    """Whether `path` is `directory` or below it (both normalised, `/`-separated, "." for the root)."""
    return directory in (".", path) or path.startswith(directory.rstrip("/") + "/")


type Condition = Callable[[Command], bool]


def starts(*prefixes: tuple[str, ...]) -> Condition:
    """Whether a command starts with one of `prefixes`: a program by name and its subcommands (`("cargo", "audit")`)."""
    return lambda command: starts_with(resolved(command), *prefixes) is not None


def with_option(*names: str) -> Condition:
    """Whether a command gives one of the options `names`, alone or with a value (`--coverage=lcov`)."""
    return lambda command: has_option(resolved(command), *names)


def all_of(*conditions: Condition) -> Condition:
    return lambda command: all(condition(command) for condition in conditions)


def any_of(*conditions: Condition) -> Condition:
    return lambda command: any(condition(command) for condition in conditions)


def when(matches: Condition, run: Callable[[], Run]) -> Claim:
    """A claim that gives `run()` for each command `matches` accepts."""
    return lambda command, _facts: run() if matches(command) else None


def handling(aspect: str) -> Callable[[], frozenset[str]]:
    """The languages known tools handle for `aspect`, computed lazily since plugins add tools."""
    return component_cache(lambda: frozenset().union(*(tool.languages for tool in tools_for(aspect))))


@component_cache
def tools_for(aspect: str) -> tuple[Tool, ...]:
    """The tools now known that can provide `aspect`."""
    return tuple(tool for tool in known_tools() if aspect in tool.can)


def _agreed(runs: list[Run], field: str) -> str:
    """`field` of every run when all give the same, else "": one aspect's qualifier need not hold for another. A
    linter's fixes that are not kept (`CORRECTS`) hold for the run: as a formatter, those fixes enforce nothing either
    (its level says so)."""
    first, *rest = (str(getattr(run, field)) for run in runs)
    if all(found == first for found in rest):
        return first
    return CORRECTS if field == "advisory" and any(run.advisory == CORRECTS for run in runs) else ""


def combined(*tools: Tool) -> Tool:
    """One tool with every aspect of `tools`, the same program serving several practices (RuboCop formats and lints)."""

    def claims(command: Command, facts: Facts) -> Run | None:
        runs = [run for tool in tools if (run := tool.claims(command, facts)) is not None]
        if not runs:
            return None
        # Why a run can't fail, or is weaker, holds for the combined run when every aspect says so (hadolint's
        # `--failure-threshold` weakens its lints and its security rules alike).
        agreed = functools.partial(_agreed, runs)
        return Run(
            provides={aspect: levels for run in runs for aspect, levels in run.provides.items()},
            read=tuple(dict.fromkeys(path for run in runs for path in run.read)),
            heuristic=any(run.heuristic for run in runs),
            advisory=agreed("advisory"),
            inert=agreed("inert"),
            ungated=agreed("ungated"),
            unsettled=agreed("unsettled"),
            unlanded=next((run.unlanded for run in runs if run.unlanded), ""),  # only a formatter's fixes land
        )

    return Tool(
        name=tools[0].name,
        languages=frozenset().union(*(tool.languages for tool in tools)),
        can={aspect: levels for tool in tools for aspect, levels in tool.can.items()},
        claims=claims,
        reads=tuple(dict.fromkeys(name for tool in tools for name in tool.reads)),
        definitions={aspect: found for tool in tools for aspect, found in tool.definitions.items()},
        required=frozenset().union(*(tool.required for tool in tools)),
    )


def known_tools() -> tuple[Tool, ...]:
    """Every tool defined by the build systems, shared tools or profiles."""
    return known(Tool)


def _scope(command: Command, trees: Iterable[str] = ()) -> tuple[str, ...]:
    """The directories a run covers: where it runs; the whole project for a variable directory or a build tree
    outside it that the job configures from it (`trees`, upstream #770); none elsewhere outside it."""
    directory = command.directory or "."
    if directory.startswith("$") or any(within(directory, tree) for tree in trees if tree.startswith("/")):
        return (".",)
    if directory.startswith(("/", "..")):
        return ()  # outside the project: it covers none of the project's code
    return (str(PurePosixPath(directory)),)


# A folder that is one variable or substitution (`$dir`, `$(dirname ${M})`), as a loop over folders gives.
# An option given only when a variable is set (`${CI:+--tap}`).
_OPTION_IF_SET = re.compile(r"\$\{\w+:?\+-[^}]*\}")
_LONE_VARIABLE = re.compile(r"\$(?:\w+|\{\w+\}|\([^()]*(?:\([^()]*\)[^()]*)*\))")

# Commands that stop at a nested Go module (policy/command_lines.toml).
_BOUNDED = tuple(tuple(found) for found in policy_tables.load("command_lines")["go_module_bounded"])
# Programs whose first word is a subcommand, never a path (policy/command_lines.toml).
_SUBCOMMANDS = frozenset(policy_tables.load("command_lines")["programs_with_subcommands"])
_FILTERS: Mapping[str, Mapping[str, Any]] = policy_tables.load("command_lines")["filters"]
_OUTSIDE = re.compile(rf"\$\{{?(?:{'|'.join(policy_tables.load('command_lines')['outside_variables'])})\b")
_PATHLESS = frozenset(policy_tables.load("command_lines")["pathless_programs"])
_SCRIPT_INTERPRETERS = frozenset(policy_tables.load("command_lines")["script_interpreters"])
_SCRIPT_SUFFIXES = frozenset(policy_tables.load("command_lines")["script_suffixes"])
_REPORTS_MEASURED = {
    name: frozenset(words) for name, words in policy_tables.load("command_lines")["reports_measured"].items()
}

# The characters that make a path a glob.
_GLOB = re.compile(r"[*?\[]")

# What writes a file in a command line: a redirection, tee or touch.
# How an advisory run of an unmaintained tool starts, one that corrects what it can, one failing only on new
# findings, and one whose SARIF a pull request's code-scanning check reads: in effect, but weaker (it warns; see
# `judging.not_enforced`).
UNMAINTAINED = "it is unmaintained"
CORRECTS = "it corrects what it can and fails only on the rest"
FIXES_ONLY = "it only fixes what it can, and fails on nothing it leaves"
NEW_FINDINGS_ONLY = "it fails only on the findings a change adds"
CODE_SCANNING = (
    "it fails only GitHub's code-scanning check, on new alerts above the threshold the repository's settings choose"
)
# A linter told to fail only on findings of a severity above the lowest (hadolint's `--failure-threshold warning`).
ABOVE_THRESHOLD = "it fails only on findings at or above its failure threshold"
# A test of an image that only builds it: the core of testing it, not the rest (docs/rules.md, Dockerfiles).
BUILT_ONLY = "it only builds the image, and runs nothing in it"
# A test run whose CI passes with some tests failing (decent_ci's `test_warn_limit`).
TOLERATES_FAILURES = "it passes with some tests failing"
# Each weaker way to run, with the row of `policy/causes.toml` it lands on (#931).
WEAKER_CAUSES = {
    UNMAINTAINED: "weaker-tool",
    CORRECTS: "fix-mode",
    FIXES_ONLY: "fix-mode",
    NEW_FINDINGS_ONLY: "new-findings-only",
    CODE_SCANNING: "alert-threshold",
    ABOVE_THRESHOLD: "alert-threshold",
    BUILT_ONLY: "core-only",
    TOLERATES_FAILURES: "alert-threshold",
}
WEAKER = tuple(WEAKER_CAUSES)


# A launcher's input that is not known (xargs reading from a file, or from no command on its line).
_UNFED = Listed(unread="what its input lists")


# A variable or command substitution left after CI values are substituted (`$FILES`, `${{ x }}`, `$(git ls-files)`),
# not a literal `$` (the end of a regular expression).
_VARIABLE = re.compile(r"\$[\w{(]|^`")


def _first_word(argv: tuple[str, ...]) -> int:
    """Where words that may name paths start: after the program and its subcommand, if any (`ruff check`), or the
    script an interpreter runs (`texlua l3build.lua`)."""
    if program(argv) in _SCRIPT_INTERPRETERS and any(
        PurePosixPath(word).suffix in _SCRIPT_SUFFIXES for word in argv[1:2]
    ):
        return 2
    if program(argv) not in _SUBCOMMANDS:
        return 1
    options = 1
    while options < len(argv) and argv[options].startswith("-"):
        options += 2 if _global_value(argv, argv[options]) else 1
    return min(options + 1, len(argv))


@functools.cache
def global_valued_options() -> Mapping[str, frozenset[str]]:
    """Each listed program's options before its subcommand that take a value (policy/command_lines.toml's
    `global_valued_options`)."""
    table = policy_tables.load("command_lines")["global_valued_options"]
    return {name: frozenset(options) for name, options in table.items()}


def _global_value(argv: tuple[str, ...], option: str) -> bool:
    """Whether the word after `option`, before the subcommand, is its value (#829)."""
    listed = global_valued_options().get(program(argv))
    return takes_value(argv, option) if listed is None else option in listed


def unexpanded(word: str) -> bool:
    """Whether a word is still a variable (see `_VARIABLE`)."""
    return _VARIABLE.search(word) is not None


@functools.cache
def _path_options() -> Mapping[str, frozenset[str]]:
    """The options that give each program the files it checks (policy/command_lines.toml)."""
    table = policy_tables.load("command_lines")["path_options"]
    return {found["program"]: frozenset(found["options"]) for found in table}


def _candidates(argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """The words of `argv` that may name paths, each with the word before it (see `_given`, `_filtered`)."""
    spec = _FILTERS.get(program(argv))
    if spec is None:
        return _given(argv, _first_word(argv))
    # The word before a path after a filter is no option, whichever it is.
    return (("", word) for word in _filtered(argv, spec))  # pragma: no mutate


def _filtered(argv: tuple[str, ...], spec: Mapping[str, Any]) -> Iterator[str]:
    """The words of a filter program's command that may name paths (policy/command_lines.toml's `filters`): those
    after its filter, with no option nor an option's values (`--indent=2` holds its own)."""
    subcommand = any(argv[1:2] == (name,) for name in spec["subcommands"])
    words = iter(argv[2:] if subcommand else argv[1:])
    filtered = any(word.partition("=")[0] in spec["filter_files"] for word in argv)
    for word in words:
        if word in spec["rest_not_paths"]:
            return
        if word.startswith("-"):
            for _ in itertools.islice(words, spec["values"].get(word, 0)):
                pass
        elif filtered:
            yield word
        else:
            filtered = True


def _given(argv: tuple[str, ...], start: int) -> Iterator[tuple[str, str]]:
    """The words of `argv` from `start` that may name paths, each with the word before it.

    A path option's value (policy/command_lines.toml) is split at commas into paths.
    """
    options = _path_options().get(program(argv), frozenset())
    for before, word in zip(argv[start - 1 :], argv[start:], strict=False):
        name, equals, value = word.partition("=")
        if before in options or (equals and name in options):
            yield from (("", part) for part in (value if equals else word).split(",") if part)
        else:
            yield before, word


def _judged_words(argv: tuple[str, ...], directory: str, listings: list[Listed]) -> Iterator[tuple[str, str, bool]]:
    """The words of `argv` to judge as paths, each with the word before it and whether it is an option's value; what a
    variable lists goes to `listings`. Where a path is from a variable folder (`cd "$dir"` in a loop) is not known:
    none is judged there."""
    unknown_folder = _LONE_VARIABLE.fullmatch(directory) is not None
    for before, word in _candidates(argv):
        valued = takes_value(argv, before)
        if unexpanded(word) and not _OUTSIDE.match(word):
            listings.extend(_listing(valued, word, directory))
        elif not unknown_folder:
            yield before, word, valued


def _listing(valued: bool, word: str, directory: str) -> tuple[Listed, ...]:
    """What a variable word gives a command: its substitution's listing, or unknown files.

    Nothing for an option (`--ignore=$WARNINGS`), one only set when a variable is (`${CI:+--tap}`), or an option's
    value (`--config $FILE`).
    """
    if word.startswith("-") or _OPTION_IF_SET.fullmatch(word) or valued:
        return ()
    return (substituted(word, directory) or Listed(unread=f"`{word}`"),)


def _with_listings(found: list[str], listings: list[Listed]) -> Listed:
    """The paths `found` plus what `listings` give: unknown if one is, all of its scope if one lists every file. An
    unknown part of what a listing lists is unknown within its paths (upstream #787)."""
    excluded: list[str] = []
    for listing in listings:
        if listing.unread:
            bound = tuple(dict.fromkeys((*found, *listing.paths))) if listing.paths else ()
            return Listed(paths=bound, excluded=(*excluded, *listing.excluded), unread=listing.unread)
        if not listing.paths:
            return Listed(excluded=listing.excluded)
        found = [*found, *listing.paths]
        excluded.extend(listing.excluded)
    return Listed(paths=tuple(dict.fromkeys(found)), excluded=tuple(excluded))


# Whether a path a run of tests reads is there when it runs (see `_Sources.unmade`).
_THERE, _MISSING, _UNKNOWN = "there", "missing", "unknown"


class _Tracked:
    """The repository's files and folders; not `known` when the facts don't list them."""

    def __init__(self, facts: Facts) -> None:
        from project_validator.facts.repository import RepositoryFiles

        found = facts.of(RepositoryFiles)
        self.known = bool(found)
        self.files = found[0].paths if found else frozenset()
        self.folders = frozenset(str(parent) for path in self.files for parent in PurePosixPath(path).parents)

    def holds(self, path: str) -> bool:
        """Whether `path` is a file or a folder of the repository, or a glob that matches one of its files."""
        if path in self.files or path in self.folders:
            return True
        return bool(_GLOB.search(path)) and any(globbed(found, path) for found in self.files)


@functools.cache
def _test_run_paths() -> tuple[tuple[str, ...], ...]:
    """Test runners whose positional arguments are paths (policy/inert_commands.toml's `test_run_paths`)."""
    return tuple(tuple(found["program"]) for found in policy_tables.load("inert_commands")["test_run_paths"])


@functools.cache
def _path_arguments() -> frozenset[str]:
    """Programs whose positional words are all paths (policy/inert_commands.toml's `path_arguments`, #757)."""
    return frozenset(policy_tables.load("inert_commands")["path_arguments"]["programs"])


def _launches(launcher: Command, command: Command) -> bool:
    """Whether `launcher` runs `command` (see `facts.expansion.launcher`)."""
    return (
        launcher is not command
        and launcher.origin == command.origin
        and launcher.origin in command.via[len(launcher.via) :]
    )


def names_test_paths(command: Command) -> bool:
    """Whether `command` runs a test runner on the paths it names (`pytest tests/a`; see `_test_run_paths`)."""
    return any(_read_paths(resolved(command)))


def _word_path(directory: str, word: str) -> str:
    """The path a named word stands for, from `directory`: Go's `./...` is a folder and below, Bazel's `//...` the
    whole workspace."""
    base = word.removesuffix("/...")
    return joined(directory, "." if set(base) <= {"/"} else base)


def _read_paths(argv: tuple[str, ...]) -> Iterator[str]:
    """The positional arguments before `--` that a test runner reads as paths (see `_test_run_paths`)."""
    words = before_separator(argv)
    if any(starts_with(words, runner) for runner in _test_run_paths()):
        yield from path_words(words)


def path_words(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The words of a command that may name what it reads: after its program, subcommand or filter, no option nor an
    option's value (see `_given`)."""
    return tuple(
        word for before, word in _candidates(argv) if not word.startswith("-") and not takes_value(argv, before)
    )


def builds(command: Command) -> bool:
    """Whether `command` is a build, which writes files without naming them (policy/inert_commands.toml): its program
    also by a versioned or cross-compiling name (`g++-13`, `aarch64-linux-gnu-g++`, #773)."""
    table = policy_tables.load("inert_commands")
    argv = resolved(command)
    name = _VERSION_SUFFIX.sub("", program(argv))
    target = name.rpartition("-")[2]
    named = (target if target in table["cross_compilers"] else name, *argv[1:])
    return starts_with(named, *(tuple(found) for found in table["builds"])) is not None


def build_trees(command: Command) -> Iterator[str]:
    """The build trees a configure command makes, from the project's root: those it names (`cmake -B build`,
    `-Bbuild`, `meson setup build`), else where a cmake configure runs (`cd build && cmake ..`), outside the project
    only where it configures the checkout (`cd /tmp/build && cmake "$GITHUB_WORKSPACE"`)."""
    from project_validator.build_systems.cmake.build import cmake_configures  # it imports this module's users

    directory = command.directory or "."
    argv = resolved(command)
    named = [posixpath.normpath(posixpath.join(directory, tree)) for tree in _trees_named(argv)]
    yield from named
    inside = not directory.startswith("/")
    if not named and cmake_configures(argv) and (inside or _configures_the_checkout(argv)):
        yield posixpath.normpath(directory)


def _trees_named(argv: tuple[str, ...]) -> Iterator[str]:
    """The build trees a configure command names (see `build_trees`)."""
    if program(argv) == "cmake":
        yield from option_values(argv, "-B")
    elif program(argv) == "meson" and argv[1:2] == ("setup",):
        words, _options = positional(argv[1:], _MESON_SETUP_WITH_VALUE)
        yield from words[:1]


_MESON_SETUP_WITH_VALUE = frozenset(policy_tables.load("command_lines")["meson_setup_options_with_a_value"])


def _configures_the_checkout(argv: tuple[str, ...]) -> bool:
    """Whether a cmake command configures the project's checkout where it runs: its source is the checkout
    (`cmake "$GITHUB_WORKSPACE"`, `-S "$GITHUB_WORKSPACE"`) and it names no other build tree."""
    from project_validator.facts.expansion import WORKSPACES  # expansion imports this module's users

    named = any(word.startswith("-B") for word in argv)
    return not named and any(word.removesuffix("/") in WORKSPACES for word in argv[1:])


def _named_paths(command: Command) -> Iterator[str]:
    """The paths a command may make: its words, option values (`-Bbuild`) and redirections; never a variable."""
    directory = command.directory or "."
    for word in (*resolved(command)[1:], *written_paths(command.line)):
        _, equals, value = word.partition("=")
        found = value if equals else word[2:] if word.startswith("-") and not word.startswith("--") else word
        if found and not unexpanded(found):  # an option (`--verbose`) names no project path
            yield joined(directory, found)


class _Sources:
    """The project's source files, the suffixes of each language's, and the files each job's commands write."""

    def __init__(self, facts: Facts) -> None:
        from project_validator.facts.structure import BuildFile, SourceFile
        from project_validator.facts.testing import TestFile

        found = facts.of(SourceFile)
        self.builds = frozenset(build.origin.path for build in facts.of(BuildFile))
        # Test files are their language's files too (urchin's suffixless scripts are no recorded source).
        tests = {test.origin.path: test.language for test in facts.of(TestFile)}
        self.of_path = {**tests, **{source.path: source.language for source in found}}
        self.paths = frozenset(self.of_path)
        self.directories = frozenset(str(parent) for path in self.paths for parent in PurePosixPath(path).parents)
        self.languages = {PurePosixPath(source.path).suffix: source.language for source in found if source.language}
        self.written: dict[str, set[str]] = {}
        self.jobs: dict[str, list[Command]] = {}
        for command in facts.of(Command):
            # A launched command's own words name what a wrapper runs (`sudo tee`).
            made = (*written_paths(command.line), *file_operands(resolved(command)), *build_trees(command))
            self.written.setdefault(command.job, set()).update(made)
            self.jobs.setdefault(command.job, []).append(command)
        self.tracked = _Tracked(facts)
        from project_validator.facts.structure import Unit

        # Go modules (`stops` never names the one a command runs in, so the root's is none), and the folders a go.work
        # makes one workspace (where `./...` crosses modules).
        self.go_modules = tuple(unit.directory for unit in facts.of(Unit) if "Go modules" in unit.build_systems)
        self.go_workspaces = tuple(directory_of(path) for path in self.builds if PurePosixPath(path).name == "go.work")

    def stops(self, command: Command) -> tuple[str, ...]:
        """The nested Go modules a module-bounded command (policy/command_lines.toml) does not enter from where it runs,
        unless a go.work at or above that folder joins them. A variable folder (`cd "$dir"` in a loop over modules)
        may be any module: no stops."""
        if not self.go_modules or not any(starts_with(resolved(command), found) is not None for found in _BOUNDED):
            return ()
        if _LONE_VARIABLE.fullmatch(command.directory or ""):
            return ()
        here = str(PurePosixPath((command.directory or ".").removeprefix("./") or "."))
        if any(within(here, workspace) for workspace in self.go_workspaces):
            return ()
        return tuple(module for module in self.go_modules if module != here and within(module, here))

    def runner(self, command: Command) -> Command:
        """The command `command` finally runs through launchers (`uv run python -m pytest` runs `pytest`), or itself.

        A coverage tool on a test run checks what the runner is given (upstream #575).
        """
        launched = (found for found in self.jobs.get(command.job, []) if _launches(command, found))
        return max(launched, key=lambda found: len(found.via), default=command)

    def _runner_paths(self, command: Command) -> Iterator[str]:
        """Words that may be paths a test run reads: its runner's, and the launched program (`kcov out/ build/t`)."""
        runner = self.runner(command)
        argv = resolved(runner)
        if runner is not command and argv:
            yield argv[0]
        yield from _read_paths(argv)

    def named(self, command: Command, languages: frozenset[str]) -> Listed:
        """The project paths of `languages` a command names: folders, files, globs and listings (upstream #333).

        No paths (all of its scope) when it names `.` or a build file of another language (sblint's `shop.asd`).
        `unread` when a path is a variable or a listing is not followed. Paths holding none of the languages' files,
        or outside the checkout, are `missed`; paths from a variable folder are not judged.
        """
        directory = command.directory or "."
        found, missed = list[str](), list[str]()
        doubts: list[tuple[str, str, str]] = []
        if program(argv := resolved(command)) in _PATHLESS:
            return Listed()
        listings = [] if command.fed is None else [listed(command.fed, directory) if command.fed else _UNFED]
        paths_only = not _path_arguments().isdisjoint(program_names(argv))
        for before, word, valued in _judged_words(argv, directory, listings):
            if _OUTSIDE.match(word):  # outside the checkout: none of the project's files, where known (`_missing`)
                missed.extend([word] if self._recorded(languages) else [])
                continue
            path = _word_path(directory, word)
            if path in self.builds and self.of_path.get(path) not in languages:
                return Listed()
            if valued and self._doubted(argv, path):
                doubts.append((before, word, path))
                continue
            if self._holds(path, languages):
                found.append(path)
            elif self._missed(command.job, word, path, languages, before=before, valued=valued, paths_only=paths_only):
                missed.append(word)
        listings += self._doubts(doubts, languages, found, sure=bool(found or listings))
        return replace(_with_listings(found, listings), missed=tuple(missed))

    def _doubted(self, argv: tuple[str, ...], path: str) -> bool:
        """Whether a repository path after a valued option of a program whose valued options are not listed may be
        that option's value (docs/rules.md, 2026-12-19, #757): not when the options are listed or it is `.`."""
        return self.tracked.known and not lists_options(argv) and path != "." and self.tracked.holds(path)

    def _doubts(
        self, doubts: list[tuple[str, str, str]], languages: frozenset[str], found: list[str], *, sure: bool
    ) -> list[Listed]:
        """The listings the doubted (option, word, path) give, settled by `_settled`."""
        settled = (self._settled(before, word, path, languages, found, sure=sure) for before, word, path in doubts)
        return [listing for listing in settled if listing is not None]

    def _settled(
        self, before: str, word: str, path: str, languages: frozenset[str], found: list[str], *, sure: bool
    ) -> Listed | None:
        """What a doubted `word` adds: it is a path, or option `before`'s value. Beside paths named for sure (`sure`),
        that value leaves them alone: the word adds at most itself (`found` and it bound the unknown). Alone, the
        value leaves the run all its code: at least the word, so unknown unless it holds all of it (None: the
        word is a sure path, added to `found`)."""
        unread = f"`{word}` or all its code: `{before}` may take it"
        holds = self._holds(path, languages)
        if sure:
            return Listed(paths=(*found, path), unread=unread) if holds else None
        if holds and self._covers(path, languages):
            found.append(path)
            return None
        return Listed(unread=unread)

    def _covers(self, path: str, languages: frozenset[str]) -> bool:
        """Whether `path` holds every recorded file of `languages`."""
        return all(within(file, path) for file, language in self.of_path.items() if language in languages)

    def _missed(
        self, job: str, word: str, path: str, languages: frozenset[str], *, before: str, valued: bool, paths_only: bool
    ) -> bool:
        """Whether a named word holding none of `languages`' files counts as missed. `paths_only`: the program's
        positional words are all paths (`_path_arguments`)."""
        # A file the job writes is there when it runs (see `foreign`).
        return not self._written(job, word) and (
            # A path option's value (`mvn -pl gone-module`) names a path, even as a bare word.
            not before or self._missing(valued, word, path, languages, paths_only=paths_only)
        )

    def _written(self, job: str, word: str) -> bool:
        """Whether the job writes `word`, or a build tree holding it (`mull-runner build/tests` after `cmake -B
        build`)."""
        written = self.written.get(job, ())
        return word in written or any(word.startswith(f"{tree.rstrip('/')}/") for tree in written)

    def _holds(self, path: str, languages: frozenset[str]) -> bool:
        """Whether `path` is a file of `languages`, a source folder, or a glob that matches source files."""
        if path in self.paths:
            return self.of_path.get(path) in languages
        return path in self.directories or bool(_GLOB.search(path) and self.matches(path))

    def _recorded(self, languages: frozenset[str]) -> bool:
        """Whether files of any of `languages` are recorded, so that a path holding none of them is known."""
        return not languages.isdisjoint(self.languages.values())

    def _missing(self, valued: bool, word: str, path: str, languages: frozenset[str], *, paths_only: bool) -> bool:
        """Whether a word is a path holding none of `languages`' files: a file of the repository, a word spelled as a
        path (`nothing/`, `/dev/null`) or with a project source suffix, or a path in one of the project's folders.

        Options and option values are skipped unless they have one of the languages' suffixes (`--check missing.py`).
        A bare word (`app`) may be a module or target, so it is not counted, unless the program is `paths_only`: its
        bare words are paths (#757).
        """
        if not self._recorded(languages):
            return False  # none of their source files is recorded (a docs site's Markdown), so nothing is known
        suffix = PurePosixPath(word).suffix
        ours = bool(suffix) and self.languages.get(suffix) in languages
        if word.startswith("-") or "://" in word or (valued and not ours):
            return False
        if "node_modules" in PurePosixPath(path).parts:
            return False  # installed packages (a runner's entry point, `node ./node_modules/jest/bin/jest.js`)
        bare = "/" not in word and not suffix and not _GLOB.search(word)
        return (paths_only and bare and not valued) or self._path_like(word, path, suffix)

    def _path_like(self, word: str, path: str, suffix: str) -> bool:
        """Whether a word is spelled or found as a path of the project."""
        # A file of the repository, a folder (`nothing/`), an absolute path, a source suffix, or a path in a folder of
        # the project; a task (`__.test`, `Test/scalafmtCheck`) or a program the build makes (`./test`) is not one.
        parent = directory_of(path)
        known = bool(suffix) and suffix in self.languages
        # An MSBuild switch (`/p:CollectCoverage=true`) is no absolute path.
        spelled = word.endswith("/") or (word.startswith("/") and ":" not in word)
        there = path in self.paths or self.tracked.holds(path)
        return there or known or spelled or ("/" in word and parent != "." and parent in self.directories)

    def unmade(self, command: Command, tool: Tool) -> str | Unknown:
        """Why a test run checks nothing: no path it reads exists in the repository or earlier in its job (#476).

        Unknown when a path may exist but can't be known (an unmatched glob); else "". Variables are not judged.
        """
        if not self.tracked.known:
            return ""
        found = [(word, state) for word in self._runner_paths(command) if (state := self._there(command, word))]
        if not found or any(state == _THERE for _, state in found):
            return ""
        if unknown := [word for word, state in found if state == _UNKNOWN]:
            reason = f"whether a path it names is there when it runs is not known: {', '.join(unknown)}"
            return Unknown(
                origin=command.origin,
                subject=f"the {tool.name} run",
                reason=reason,
                hides="settings",
                tools=(tool.name,),
            )
        named = ", ".join(word for word, _ in found)
        return f"no path it names is in the repository or made by an earlier step of its job: {named}"

    def _there(self, command: Command, word: str) -> str:
        """Whether a path a test run reads exists then: `_THERE`, `_MISSING` or `_UNKNOWN`; "" when not judged.

        Not judged: variables, bare words that may be test names, paths outside the project.
        """
        # An unresolved variable is not judged (upstream #476).
        if unexpanded(word) or (command.directory is not None and command.directory.startswith("$")):
            return ""
        if word.startswith("/") or "://" in word:
            return _MISSING if word == "/dev/null" else ""
        # pytest's `tests/test_app.py::test_x` names a test in a file; Go's `./...` is a folder and below.
        # `joined` drops a folder's trailing `/`.
        path = joined(command.directory, word.partition("::")[0].removesuffix("/..."))
        if path.startswith(("/", "..")):
            return ""
        if self.tracked.holds(path) or self._made_before(command, path):
            return _THERE
        # A word with no folder and no suffix (`app`) may be a test's name.
        if "/" not in word and not PurePosixPath(word).suffix:
            return ""
        return _UNKNOWN if _GLOB.search(path) else _MISSING

    def _made_before(self, command: Command, path: str) -> bool:
        """Whether an earlier step of the job makes `path`: it names the path or a folder around or in it
        (`cmake -B build`), or it is a build, which may make any path but its inputs.
        """
        job = self.jobs.get(command.job, [])
        before = job[: next((at for at, found in enumerate(job) if found is command), None)]  # all, if not in it
        # A launcher of the command (`python -m pytest gone/`) makes nothing it names.
        earlier = [found for found in before if not _launches(found, command)]
        if any(builds(found) for found in earlier) and not self._read_by_builds(path):
            return True
        made = (found for before in earlier for found in _named_paths(before) if not self.tracked.holds(found))
        return any(within(path, found) or within(found, path) for found in made)

    def _read_by_builds(self, path: str) -> bool:
        """Whether `path`'s suffix marks a source or build file: what a build reads, never makes."""
        suffix = PurePosixPath(path).suffix
        return bool(suffix) and (suffix in self.languages or any(build.endswith(suffix) for build in self.builds))

    def unreached(self, run: ToolRun, said: Iterable[str]) -> str:
        """Why `run`'s settings leave it no file in its scope (`.prettierignore` holding `*`); else "" (#477)."""
        held, reached = self._reached(run)
        return f"{BY_SETTINGS}leave it no file to check: {'; '.join(said)}" if held and not reached else ""

    def missed_languages(self, run: ToolRun) -> frozenset[str]:
        """The languages in `run`'s scope that its file selection leaves out, when it reaches some file (upstream #565).

        E.g. MegaLinter's `CPP_CLANG_FORMAT` checks no C file.
        """
        held, reached = self._reached(run)
        return frozenset(held - reached) if reached else frozenset()

    def _reached(self, run: ToolRun) -> tuple[set[str], set[str]]:
        """The languages with files in `run`'s scope, and those it reaches, when something selects its files."""
        held: set[str] = set()
        reached: set[str] = set()
        if not (run.excluded or run.included):
            return held, reached
        for path, language in self.of_path.items():
            if language in run.languages and language not in reached and any(within(path, s) for s in run.scope):
                held.add(language)
                if run.reaches(path):
                    reached.add(language)
        return held, reached

    def matches(self, pattern: str) -> bool:
        return any(globbed(path, pattern) for path in self.paths)

    def foreign(self, command: Command, languages: frozenset[str]) -> bool:
        """Whether the command names only source files the job wrote, so it covers no project code."""
        named = [
            word
            for word in resolved(command)[1:]
            if not word.startswith("-") and self.languages.get(PurePosixPath(word).suffix) in languages
        ]
        written = self.written.get(command.job, set())
        return bool(named) and all(
            word in written and joined(command.directory, word) not in self.paths for word in named
        )


def _claimed(tool: Tool, command: Command, facts: Facts) -> Run | Unknown | None:
    """The run of `tool` that `command` is, if any; unknown when a command line it reads does not parse, or when
    what it provides is (a tool started behind a guard its environment does not settle)."""
    try:
        run = tool.claims(command, facts)
    except ShellSyntaxError as error:
        return _unsettled(tool, command, f"a command line it reads does not split into words: {error}")
    return _unsettled(tool, command, run.unsettled) if run and run.unsettled and not any(run.provides.values()) else run


def claimed_by(tool: Tool, command: Command, facts: Facts) -> Run | None:
    """The run of `tool` that `command` is, if any; None also where a command line it reads does not split."""
    run = _claimed(tool, command, facts)
    return run if isinstance(run, Run) else None


def _required(tool: Tool, command: Command) -> Unknown:
    """Unknown: the command runs `tool` only under a requirement the checkout does not settle."""
    return _unsettled(tool, command, f"{command.line!r} runs only if {command.requires}")


def _unsettled(tool: Tool, command: Command, reason: str) -> Unknown:
    return Unknown(
        origin=command.origin, subject=f"the {tool.name} run", reason=reason, hides="settings", tools=(tool.name,)
    )


def checks_nothing(command: Command, facts: Facts) -> str:
    """Why `command` checks no code, else "" (upstream #576), so its compiler flags count nowhere.

    Either an option only prints (`cmake -Werror --version`), or a C/C++ compiler gets only missing inputs
    (`g++ -Werror /dev/null`).
    """
    if why := _inert(command):
        return why
    argv = resolved(command)
    if not argv or not COMPILERS.match(argv[0]):
        return ""
    sources = facts.shared("sources", lambda: _Sources(facts))
    inputs = _compiler_inputs(argv)
    states = [state for word in inputs if (state := sources._there(command, word))]
    if not states or any(state != _MISSING for state in states):
        return ""
    return f"no input it compiles is in the repository or made by an earlier step of its job: {', '.join(inputs)}"


def _compiler_inputs(argv: tuple[str, ...]) -> tuple[str, ...]:
    """A C/C++ compiler's input words: neither options nor their values (policy/inert_commands.toml)."""
    valued = frozenset(policy_tables.load("inert_commands")["compiler_valued_options"]["options"])
    words, _ = positional(argv, valued)
    # MSVC's options start with `/` and a capital (`/Fo`, `/W4`); a path does not.
    return tuple(word for word in words if not (word.startswith("/") and word[1:2].isupper()))


def tool_runs(facts: Facts, tools: Iterable[Tool]) -> Iterator[ToolRun | InertRun | Unknown]:
    """The run of each of `tools` that each command is: a `ToolRun`, an `InertRun`, or unknown if unparsable."""
    from project_validator.facts.local import LOCAL, LocalRun
    from project_validator.facts.testing import NoTestSelected

    tools = tuple(tools)
    sources = _Sources(facts)
    scopes = functools.cache(lambda name: _scoped(name, facts))
    selects = {(found.origin, found.job, found.words): found for found in facts.of(NoTestSelected)}
    measured: dict[tuple[str, str], list[ToolRun]] = {}
    # Local automation's commands too (`facts.local`): detected, though they cannot gate.
    for command in (*facts.of(Command), *(found.command for found in facts.of(LocalRun))):
        if runs_nothing(command):
            continue  # a tool it only names is not run
        inert = _inert(command)
        nothing = selects.get((command.origin, command.job, command.words))
        for tool in tools:
            run = _claimed(tool, command, facts)
            if isinstance(run, Unknown):
                if command.job != LOCAL:  # what local automation runs hides nothing
                    yield run
            elif run is not None and any(run.provides.values()):
                why = inert or _unselected(tool, command, run, nothing)
                if isinstance(why, Unknown):
                    yield why
                    continue
                read = _read_alone(tool.name, command, facts)
                scoped = scopes(tool.name).at(_settings_directory(tool.name, command), read)
                for found in _judged(tool, command, run, why, sources, scoped):
                    yield _measured_by(found, command, measured)


def _unselected(tool: Tool, command: Command, run: Run, nothing: NoTestSelected | None) -> str | Unknown:
    """Why the run of `tool` selects no test (`NoTestSelected`), else "". One whose selection is not read is, like a
    command not read, unknown where no run read reaches (docs/rules.md section 8, #889)."""
    if nothing is None or not set(run.provides) <= nothing.aspects:
        return ""
    if not nothing.unread:
        return nothing.reason
    return Unknown(
        origin=command.origin,
        subject=f"the {tool.name} run",
        reason=nothing.reason,
        tools=(tool.name,),
        job=command.job,
    )


def _measured_by(
    found: ToolRun | InertRun | Unknown, command: Command, measured: dict[tuple[str, str], list[ToolRun]]
) -> ToolRun | InertRun | Unknown:
    """A report of what earlier runs of the tool in the job measured (`coverage report`) reaches what they did, also
    where the settings name other paths: a run's options replace them (upstream #763). Its own options keep to their
    paths (`--include`)."""
    if not isinstance(found, ToolRun):
        return found
    argv = resolved(command)
    runs = measured.setdefault((command.job, found.tool), [])
    # `argv[1:3]` is empty exactly when `argv[1:2]` is.
    if argv[1:2] and argv[1] in _REPORTS_MEASURED.get(program(argv), ()):  # pragma: no mutate
        if runs and all(run.included for run in runs) and not _excluded_by_options(found.tool, command).included:
            return replace(found, included=tuple(dict.fromkeys(item for run in runs for item in run.included)))
        return found
    runs.append(found)
    return found


def _judged(
    tool: Tool, command: Command, run: Run, inert: str, sources: _Sources, scoped: _Scope
) -> tuple[ToolRun | InertRun | Unknown, ...]:
    """`_judged_run` for the languages the run analyses, with its other languages and what it leaves unsettled
    (#589) beside it."""
    from project_validator.facts.local import LOCAL

    languages, rest = _analysed(tool, command, run)
    named = replace(tool, languages=languages)
    found = (*rest, *(_judged_run(named, command, run, inert, sources, scoped) if languages else ()))
    if command.job == LOCAL:
        # What local automation runs hides nothing, and what it checks nothing of is no run of CI's (upstream #751).
        return tuple(one for one in found if not isinstance(one, InertRun))
    return (*found, _unsettled(tool, command, run.unsettled)) if run.unsettled else found


def _analysed(tool: Tool, command: Command, run: Run) -> tuple[frozenset[str], tuple[InertRun | Unknown, ...]]:
    """The languages of `tool` that `run` says it analyses (see `Run.only`; all, when it names none), and what the
    others are: left out (an inert run) or not known."""
    if (only := run.only) is None or not (missed := tool.languages - only.languages):
        return tool.languages, ()
    rest: InertRun | Unknown = InertRun(
        origin=command.origin, job=command.job, tool=tool.name, languages=missed, reason=only.why
    )
    if only.unknown:
        rest = replace(_unsettled(tool, command, only.why), languages=missed)
    return tool.languages - missed, (rest,)


def _judged_run(
    tool: Tool, command: Command, run: Run, inert: str, sources: _Sources, scoped: _Scope
) -> tuple[ToolRun | InertRun | Unknown, ...]:
    """The run of `tool` that `command` is, inert or narrowed where it checks nothing, or unknown.

    Inert when its options, settings or missing test paths leave it nothing; unknown under an unsettled requirement or
    when its test paths' existence can't be known.
    """
    missed = inert or run.inert or _missed(tool, command, run, sources.named(command, tool.languages))
    if isinstance(why := missed or _unmade(tool, command, run, sources), Unknown):
        return (why,)
    if why:
        return (InertRun(origin=command.origin, job=command.job, tool=tool.name, languages=tool.languages, reason=why),)
    if command.requires:
        return (_required(tool, command),)
    options = _excluded_by_options(tool.name, command)
    # Paths its options include replace those its settings include, as a command line overrides a settings file.
    if options.included:
        scoped = replace(scoped, included=options.included)
    found = _tool_run(tool, command, run, sources, replace(scoped, excluded=(*scoped.excluded, *options.excluded)))
    selected = _selected_by(command)
    said = (*scoped.said, *options.said, *selected)
    if why := sources.unreached(found, said):
        return (InertRun(origin=command.origin, job=command.job, tool=tool.name, languages=tool.languages, reason=why),)
    return _narrowed(found, sources.missed_languages(found), said)


def _selected_by(command: Command) -> tuple[str, ...]:
    """The file patterns the caller of `command` selects and excludes (a pre-commit hook's `files:`, `exclude:`)."""
    said = (("selects", command.included), ("excludes", command.excluded))
    return tuple(
        f"what runs it {verb}: {', '.join(found[1] for found in patterns)}" for verb, patterns in said if patterns
    )


def _narrowed(found: ToolRun, missed: frozenset[str], said: Iterable[str]) -> tuple[ToolRun | InertRun, ...]:
    """Split a run that reaches only some of its languages into a run for those and an inert run (upstream #565)."""
    if not missed:
        return (found,)
    why = f"{BY_SETTINGS}leave it no file of {', '.join(sorted(missed))} to check: {'; '.join(said)}"
    narrowed = replace(found, languages=found.languages - missed)
    return narrowed, InertRun(origin=found.origin, job=found.job, tool=found.tool, languages=missed, reason=why)


def _tool_run(tool: Tool, command: Command, run: Run, sources: _Sources, scoped: _Scope) -> ToolRun:
    """The run of `tool` that `command` is: what it provides, where, and what it reaches there."""
    named = sources.named(command, tool.languages)
    return ToolRun(
        origin=command.origin,
        job=command.job,
        tool=tool.name,
        languages=tool.languages,
        provides={aspect: levels for aspect, levels in run.provides.items() if levels},
        # Naming only paths that are not there (`mvn -pl gone-module`) reaches none of the project.
        scope=()
        if sources.foreign(command, tool.languages)
        or (named.missed and not named.paths and not named.unread and not set(run.provides) <= _corpus_given())
        else _scope(command, sources.written.get(command.job, ())),
        read=run.read,
        via=command.via,
        heuristic=run.heuristic or (command.directory is not None and command.directory.startswith("$")),
        advisory=_advisory(command, run),
        ungated=run.ungated,
        # What the run itself says it reaches (vitest's typecheck.include, all_critic_ok's lib/) beats its arguments.
        paths=run.paths or named.paths,
        stops=sources.stops(command),
        unread=named.unread,
        excluded=(*scoped.excluded, *command.excluded, *((".", pattern, ANCHORED) for pattern in named.excluded)),
        # Files its caller passes (a pre-commit hook's `files:`) override its own settings, as tools do.
        included=command.included or scoped.included,
        reached=run.reached,
        unlanded=run.unlanded,
        names_rules=run.names_rules,
    )


def _advisory(command: Command, run: Run) -> str:
    """Why the run can't fail CI, else "". A run that can't fail by itself (it only reports) stays so when it runs
    late: lateness only weakens a gate."""
    found = advisory_of(command)
    if run.advisory and not run.advisory.startswith(WEAKER) and found.startswith((AFTER_MERGE, ON_LABEL)):
        return run.advisory
    return found or run.advisory


# The level of an aspect a tool runs (tests, audits, mutation testing, fuzzing).
RUNS = "runs"


def aspect_tool(
    aspect: str,
    level: str,
    *,
    name: str,
    languages: frozenset[str],
    how: str,
    claims: Claim,
    reads: tuple[str, ...] = (),
    definition: Definition | None = None,
) -> Tool:
    """A tool providing one `level` of one `aspect`: `how` to run it, and where its subject is defined, if anywhere
    (#862)."""
    definitions = NOTHING if definition is None else {aspect: definition}
    return Tool(
        name=name, languages=languages, can={aspect: {level: how}}, claims=claims, reads=reads, definitions=definitions
    )


def provided(aspect: str, *levels: str | None, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    """A run providing the non-None `levels` of `aspect`, from the settings or files `read`."""
    read = tuple(read)
    paths = (found.path if isinstance(found, Setting) else found for found in read)
    guessed = any(isinstance(found, Setting) and found.heuristic for found in read)
    return Run(
        provides={aspect: frozenset(level for level in levels if level is not None)},
        read=tuple(dict.fromkeys(paths)),
        heuristic=heuristic or guessed,
    )


__all__ = [
    "ABOVE_THRESHOLD",
    "AFTER_MERGE",
    "ANCHORED",
    "BUILT_ONLY",
    "BY_SETTINGS",
    "CODE_SCANNING",
    "CORRECTS",
    "FIXES_ONLY",
    "GLOB",
    "NEW_FINDINGS_ONLY",
    "ON_LABEL",
    "REGEX",
    "RUNS",
    "TOLERATES_FAILURES",
    "UNMAINTAINED",
    "WEAKER",
    "WEAKER_CAUSES",
    "Claim",
    "Condition",
    "Definition",
    "InertRun",
    "Levels",
    "Only",
    "Run",
    "Scope",
    "Scoping",
    "Tool",
    "ToolRun",
    "advisory_of",
    "all_of",
    "any_of",
    "aspect_tool",
    "by_settings",
    "checks_nothing",
    "claimed_by",
    "combined",
    "defined_by",
    "either",
    "handling",
    "known_tools",
    "names_test_paths",
    "owner",
    "path_words",
    "pattern_matches",
    "provided",
    "reports_only",
    "runs_nothing",
    "setting_off",
    "settings_read",
    "starts",
    "tool_runs",
    "tools_for",
    "undone",
    "unexpanded",
    "unless_off",
    "unscoped",
    "when",
    "with_option",
    "within",
]
