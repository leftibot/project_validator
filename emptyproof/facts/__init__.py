"""The fact database: what the extractors learned about a project, each fact with where it was found.

Facts are immutable records. Extractors record them; questions query them (see docs/architecture.md). Nothing here
judges.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

from emptyproof.parsing import Span
from emptyproof.templates import SHELL, known

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

type Location = tuple[str | int, ...]

NOTHING: Mapping[str, Any] = MappingProxyType({})
DERIVED: Mapping[str, Any] = MappingProxyType({"derived": True})
"""The metadata of a field derived from a fact's others once it is made: not recorded (`as_dict`) or compared."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Origin:
    """Where a fact was found: a file and the place in it (`("jobs", "test", "steps", 3, "run")`)."""

    path: str
    at: Location = ()
    # Line (and column) in the file, when known.
    span: Span | None = None

    def __str__(self) -> str:
        """`.github/workflows/ci.yml:jobs.test.steps[3].run`; with a span, compiler-style: `Makefile:40:1 (check)`."""
        place = ""
        for part in self.at:
            place += f"[{part}]" if isinstance(part, int) else f".{part}" if place else part
        if self.span is not None:
            return f"{self.path}:{self.span} ({place})" if place else f"{self.path}:{self.span}"
        return f"{self.path}:{place}" if place else self.path


@dataclass(frozen=True, slots=True, kw_only=True)
class Fact:
    origin: Origin


@dataclass(frozen=True, slots=True, kw_only=True)
class CiConfiguration(Fact):
    """A CI configuration file, whether or not any job is read from it."""

    provider: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CiTriggers(Fact):
    """The events a CI configuration runs on, such as `push` or `pull_request`."""

    provider: str
    events: tuple[str, ...]
    # Whether a push to any branch is among them, not only one to named branches or of tags: the run then has the
    # change's own branch checked out (upstream #728).
    any_branch: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class CiJob(Fact):
    """One CI job as it runs: one combination of its matrix, on one runner.

    `id` is unique and names the job in other facts. `heuristic` jobs come from unparsed configuration; their
    commands are unknown. A job that never `builds` (pre-commit.ci) runs tools but is no build platform.
    """

    id: str
    provider: str
    name: str
    os: str
    matrix: Mapping[str, str] = NOTHING
    image: str | None = None
    # The runner's architecture (`arm64`), when its labels say (see `platforms.runner_architecture`).
    arch: str = ""
    # Service container images (a database its tests use).
    services: tuple[str, ...] = ()
    env: Mapping[str, str] = NOTHING
    heuristic: bool = False
    builds: bool = True


# Path patterns selecting a run's files: (base directory, pattern, match kind), see `facts.tools.GLOB`.
type Selection = tuple[tuple[str, str, str], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Command(Fact):
    """A command a CI job runs: its arguments as the shell splits them, after matrix values are substituted.

    `line` is as written. Unevaluable expressions (`${{ secrets.TOKEN }}`) stay as written.
    """

    job: str
    argv: tuple[str, ...]
    line: str
    env: Mapping[str, str] = NOTHING
    directory: str | None = None
    # The step's condition (GitHub's `if:`), after matrix substitution.
    condition: str | None = None
    # What the command needs to run that the checkout does not settle (a secret an `if:` tests), as written; empty
    # when it runs in CI's own runs (upstream #361).
    requires: str = ""
    # Why the command cannot fail the pipeline (`continue-on-error`); empty when its failure fails the job.
    advisory: str = ""
    # The commands that ran this one, outermost first (`npm test`, then the package's test script).
    via: tuple[Origin, ...] = ()
    # The commands piped into it, first to last (see `ShellCommand.piped`).
    piped: tuple[tuple[str, ...], ...] = ()
    # The command feeding it arguments (the `find` in `find … | xargs shellcheck`; `()` if unknown): see
    # `facts.file_lists`.
    fed: tuple[str, ...] | None = None
    # Files its runner excludes or selects (pre-commit's `exclude:` and `files:`; see `ToolRun.excluded`); inherited
    # by commands it runs.
    excluded: Selection = ()
    included: Selection = ()
    # The POSIX shell it runs in, when its job runs several scripts in one (GitLab's before_script and script, #804);
    # empty when its step's script is a shell of its own.
    shell: str = ""
    # The arguments as run (see `resolved`), derived from `argv` and `env`.
    words: tuple[str, ...] = field(init=False, repr=False, compare=False, metadata=DERIVED)

    def __post_init__(self) -> None:
        object.__setattr__(self, "words", _resolve(self.argv, self.env))


@dataclass(frozen=True, slots=True, kw_only=True)
class ShellFunctions(Fact):
    """A CI script that defines shell functions, which the scripts its job runs after it in the same shell
    (`Command.shell`) may call (#804)."""

    job: str
    shell: str
    script: str


# GitHub job ids start with their workflow's (or caller's) path.
GITHUB_WORKFLOWS = ".github/workflows/"


def whole_environment(command: Command) -> bool:
    """Whether a command's environment is only what its job sets (upstream #361): true on GitHub Actions; other
    services add variables from their settings."""
    return command.job.startswith(GITHUB_WORKFLOWS)


def resolved(command: Command) -> tuple[str, ...]:
    """The command's arguments with its environment's variables substituted; a lone variable splits into words.

    Launchers (`sudo make`) are expanded elsewhere (see `emptyproof.facts.expansion.launcher`)."""
    return command.words


def _resolve(argv: tuple[str, ...], env: Mapping[str, str]) -> tuple[str, ...]:
    if not any("$" in word for word in argv):
        return argv

    def words(word: str) -> tuple[str, ...]:
        """A lone variable splits into words, like an unquoted shell expansion (`$CABAL` with `CABAL="cabal -v"`)."""
        template = SHELL.parse(word)
        expanded = template.substituted(known(env))
        whole = template.whole is not None and expanded != word
        return tuple(expanded.split()) if whole and expanded.strip() else (expanded,)

    return tuple(found for word in argv for found in words(word))


@dataclass(frozen=True, slots=True, kw_only=True)
class ActionStep(Fact):
    """A reusable step a CI job runs, such as a GitHub action, with its inputs."""

    job: str
    uses: str
    inputs: Mapping[str, str] = NOTHING
    condition: str | None = None
    # What the step needs to run that the checkout does not settle (see `Command.requires`).
    requires: str = ""
    # Why the step cannot fail the pipeline (see `Command.advisory`).
    advisory: str = ""
    # The step's environment (workflow, job and step `env`), for actions configured by it (super-linter).
    env: Mapping[str, str] = NOTHING


@dataclass(frozen=True, slots=True, kw_only=True)
class StepReference(Fact):
    """A reusable step or workflow a CI file refers to (`actions/checkout@v4`), whether or not it runs."""

    reference: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Unknown(Fact):
    """Something an extractor could not read, so that its absence is not taken for "no".

    `hides` is what it may hide: `jobs`, a job's `commands`, its `matrix` values, or `settings` of `tools`; `steps`
    (`HIDES_NO_GATE`) where what is not read cannot gate a change (a scheduled run), so it may hide only a step CI
    runs (#973). A question counts the unknowns that may hide what it asks about.
    """

    subject: str
    reason: str
    hides: str = "commands"
    tools: tuple[str, ...] = ()
    # Languages whose questions it counts for (upstream #273); empty means every language.
    languages: frozenset[str] = frozenset()
    # The CI job whose commands led to it, when it was found following them (a script the job runs): see
    # `containment`.
    job: str = ""


# What an unknown hides where nothing it hides can gate a change (`Unknown.hides`).
HIDES_NO_GATE = "steps"


def no_gate(fact: Unknown) -> Unknown:
    """`fact`, which can hide no gate: a job or command not read where CI runs only late may still be a step (#973)."""
    return replace(fact, hides=HIDES_NO_GATE) if fact.hides in ("jobs", "commands") else fact


@dataclass(frozen=True, slots=True, kw_only=True)
class PartlyRead(Fact):
    """Something a reader could follow only in part, such as a script with a syntax error.

    What was read is used; the rest is noted, never unknown, since the limit may be the reader's.
    """

    subject: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Setting(Fact):
    """A tool setting from a configuration file.

    `key` is dotted (`run.branch`); `value` is a string, number, boolean or tuple. `heuristic` settings are matched
    in unparsed text.
    """

    tool: str
    key: str
    value: object
    heuristic: bool = False

    @property
    def path(self) -> str:
        return self.origin.path


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfigurationFile(Fact):
    """A configuration file a tool's settings reader read."""

    reader: str

    @property
    def path(self) -> str:
        return self.origin.path


class Facts:
    """Every fact about one project, in recording order, with the queries questions use."""

    __slots__ = ("_kinds", "_shared", "all")

    def __init__(self, found: Iterable[Fact] = ()) -> None:
        self.all = tuple(found)
        self._kinds: dict[type[Fact], tuple[Fact, ...]] = {}
        self._shared: dict[object, object] = {}

    def shared[T](self, key: object, compute: Callable[[], T]) -> T:
        """`compute()`, cached under `key`."""
        if key not in self._shared:
            self._shared[key] = compute()
        found = self._shared[key]
        # Not mutated: `cast` returns `found` whatever type it is given; only the type checker reads the type.
        return cast(T, found)  # pragma: no mutate

    def once[T](self, compute: Callable[[Facts], T]) -> T:
        """`compute(self)`, computed once: what holds for the facts as a whole needs no key."""
        return self.shared(compute, lambda: compute(self))

    def __iter__(self) -> Iterator[Fact]:
        return iter(self.all)

    def __add__(self, more: Iterable[Fact]) -> Facts:
        return Facts((*self.all, *more))

    def of[F: Fact](self, kind: type[F]) -> tuple[F, ...]:
        """The facts of `kind` (or a subclass), in order."""
        if kind not in self._kinds:
            self._kinds[kind] = tuple(fact for fact in self.all if isinstance(fact, kind))
        # Filled just above with facts that are instances of kind.
        return self._kinds[kind]  # type: ignore[return-value]

    def where[F: Fact](self, kind: type[F], **fields: object) -> tuple[F, ...]:
        """The facts of `kind` whose `fields` have the values given."""
        return tuple(
            fact for fact in self.of(kind) if all(getattr(fact, name) == value for name, value in fields.items())
        )

    def settings(self, tool: str, *, paths: Iterable[str] | None = None) -> tuple[Setting, ...]:
        """The settings of `tool`, in the files `paths` (in that order) or anywhere."""
        found = self.where(Setting, tool=tool)
        if paths is None:
            return found
        return tuple(setting for path in dict.fromkeys(paths) for setting in found if setting.path == path)

    def setting(self, tool: str, key: str, *, paths: Iterable[str] | None = None) -> Setting | None:
        """The first setting of `tool` called `key`, in the files `paths` (in that order) or anywhere."""
        return next((setting for setting in self.settings(tool, paths=paths) if setting.key == key), None)

    def first_file(self, reader: str, paths: Iterable[str]) -> str | None:
        """The first of `paths` that `reader` read (for tools that read the first existing file)."""
        read = {found.path for found in self.where(ConfigurationFile, reader=reader)}
        return next((path for path in paths if path in read), None)

    def configured(self, tool: str, paths: Iterable[str]) -> str | None:
        """The first of `paths` with a setting of `tool`."""
        return next((setting.path for setting in self.settings(tool, paths=paths)), None)

    def as_dicts(self) -> list[dict[str, object]]:
        return [as_dict(fact) for fact in self.all]


@runtime_checkable
class Plain(Protocol):
    """A fact value that writes its own JSON-ready form."""

    def as_dict(self) -> dict[str, object]: ...


def as_dict(fact: Fact) -> dict[str, object]:
    """A fact as JSON-ready data: its kind, then its fields."""
    data: dict[str, object] = {"kind": type(fact).__name__}
    for item in dataclasses.fields(fact):
        if not item.metadata.get("derived"):
            data[item.name] = _plain(getattr(fact, item.name))
    return data


def _plain(value: object) -> object:
    if isinstance(value, Origin):
        return str(value)
    if isinstance(value, Plain):
        return value.as_dict()  # e.g. an `Applies`
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _plain_fields(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, frozenset):
        return sorted((_plain(item) for item in value), key=repr)
    return value


def _plain_fields(value: DataclassInstance) -> dict[str, object]:
    """A nested dataclass value's non-empty fields, JSON-ready."""
    fields = (
        (item.name, getattr(value, item.name))
        for item in dataclasses.fields(value)
        if not item.metadata.get("derived")  # as for a fact's own fields (`as_dict`)
    )
    return {name: _plain(item) for name, item in fields if item is not None and item != frozenset()}


def collected(groups: Iterable[Iterable[Fact]]) -> Facts:
    return Facts(tuple(fact for group in groups for fact in group))


__all__ = [
    "DERIVED",
    "GITHUB_WORKFLOWS",
    "HIDES_NO_GATE",
    "NOTHING",
    "ActionStep",
    "CiConfiguration",
    "CiJob",
    "CiTriggers",
    "Command",
    "ConfigurationFile",
    "Fact",
    "Facts",
    "Origin",
    "PartlyRead",
    "Setting",
    "StepReference",
    "Unknown",
    "as_dict",
    "collected",
    "no_gate",
    "resolved",
    "whole_environment",
]
