"""Command expansion: the commands a command runs in turn, through package scripts, Make targets or hooks.

A `CommandExpander` knows one way a command runs others (`npm test` runs the `test` script); an `Action` knows what
a reusable CI step runs (`psf/black@stable` runs `black --check`). Expanded commands are facts in the same job, with
`via` naming the commands that led to them. Expansion recurses and stops where a definition would run itself again.
An expansion that holds only in some builds (`Only`: a recipe under `ifeq ($(OS),Windows_NT)`) is followed only in
jobs on that platform or an unknown one.
"""

from __future__ import annotations

import functools
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial
from itertools import product
from math import prod
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from emptyproof import policy_tables
from emptyproof.components import component_cache, known
from emptyproof.evidence import DEVENV, DEVENV_HOOKS, PRE_COMMIT_CONFIGURATION
from emptyproof.facts import (
    GITHUB_WORKFLOWS,
    NOTHING,
    ActionStep,
    CiJob,
    Command,
    Fact,
    Facts,
    Origin,
    PartlyRead,
    Selection,
    ShellFunctions,
    Unknown,
    no_gate,
    resolved,
)
from emptyproof.facts.arguments import option_reason, starts_with
from emptyproof.facts.build import disjuncts
from emptyproof.facts.conditions import ALWAYS, DIMENSIONS, NOT, Condition, both, only
from emptyproof.facts.exit_status import AFTER_MERGE, ON_LABEL, TESTED, Shell, masked
from emptyproof.facts.paths import joined
from emptyproof.facts.placed import Placed
from emptyproof.facts.shell import (
    POSIX,
    Dialect,
    Guard,
    ShellCommand,
    ShellSyntaxError,
    Unsplittable,
    defined_functions,
    split_script,
    split_words,
)
from emptyproof.facts.shell_values import (
    ARGUMENT_SEPARATOR,
    ARGUMENTS,
    ARRAY,
    MOST_VALUES,
    OPENED,
    Values,
    assigned,
    opens_files,
    test_holds,
    values_at,
)
from emptyproof.limits import SHELL_CALLS
from emptyproof.templates import SHELL

if TYPE_CHECKING:
    from emptyproof.core import Context
    from emptyproof.parsing import Span


@dataclass(frozen=True, slots=True, kw_only=True)
class Script:
    """Shell text a command runs, where it is defined, and the directory it runs in (if it moves)."""

    text: str
    origin: Origin
    directory: str | None = None
    # Text the shell does not split because something substitutes it first (a Make variable).
    opaque: re.Pattern[str] | None = None
    # Whether the text is a whole script file, so every variable it sets is seen; its commands are placed by their
    # position in the file.
    whole: bool = False
    # The shell that runs the text, if known; it decides whether a command's failure fails it (see `masked`).
    shell: Shell | None = None
    # Why none of its commands can fail what runs it (make's `-` recipe prefix), if so.
    advisory: str = ""
    # The shell dialect the text is read in (a batch file's is cmd's).
    dialect: Dialect = POSIX
    # Whether the text is the command's own argument (`bash -c '…'`), not a definition elsewhere. It never counts as
    # a definition running itself again: each nested string is shorter, so following ends.
    inline: bool = False
    # Files excluded from, and the only files given to, its commands (see `Command.excluded`).
    excluded: Selection = ()
    included: Selection = ()
    # The arguments (`$@`) a whole script file is run with, if known.
    arguments: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Invocation:
    """A command another runs, already split into words (its definition is not shell text)."""

    argv: tuple[str, ...]
    line: str
    origin: Origin
    # Files excluded from, and the only files given to, it (see `Command.excluded`).
    excluded: Selection = ()
    included: Selection = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Launched:
    """The command a launcher runs from its arguments (`bundle exec rake`), with the variables it sets (`env CC=x`)."""

    argv: tuple[str, ...]
    env: Mapping[str, str] = NOTHING
    # The command whose output the launcher appends as arguments (xargs, `find -exec`), if any (see `Command.fed`).
    fed: tuple[str, ...] | None = None
    # The folder it runs in, from the launcher's (`cargo -C sub`, #967); None: the launcher's own.
    directory: str | None = None


@dataclass(frozen=True, slots=True)
class Only:
    """An expansion that holds only in the builds `when` names (a recipe in a makefile conditional)."""

    expansion: Script | Invocation | Unknown
    when: Condition


type Expansion = Script | Invocation | Launched | Unknown | Only
type Expand = Callable[[Command, Context], Iterable[Expansion] | None]


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandExpander:
    """`expand` returns what a recognised command runs, or None for a command it does not recognise.

    An expander that reads no project files (a launcher) sets `anywhere`: it also expands commands run outside the
    project."""

    name: str
    expand: Expand
    anywhere: bool = False


class UnreadableInput(ValueError):
    """An action input the action cannot read (a filter that is no regex), so its commands are unknown."""


@dataclass(frozen=True, slots=True)
class Selected:
    """A command an action runs over only some files: `included` minus `excluded` (see `Command.included`).

    Example: each linter super-linter runs sees only its own file type (upstream #565)."""

    argv: tuple[str, ...]
    included: Selection = ()
    excluded: Selection = ()


def fixed_runs(*commands: tuple[str, ...]) -> Callable[[Mapping[str, str]], tuple[tuple[str, ...], ...]]:
    """An action's `runs` when its inputs change nothing: always `commands` (#860)."""
    return lambda _inputs: commands


@dataclass(frozen=True, slots=True, kw_only=True)
class Action:
    """A reusable CI step that runs known commands, which `runs` derives from the step's inputs (see `Selected`).

    `name` is the repository (`psf/black`) or Docker image, matched ignoring case and version. With `environment`,
    `runs` also gets the step's variables as `$NAME` and its `uses:` as `@uses` (super-linter). With `after`, the name
    of another action, it also gets the inputs of the job's last earlier step of that action, each as `<input>@<after>`
    (CodeQL's autobuild builds the languages its `init` step names). `advisory` says why the commands cannot fail the
    pipeline, when the inputs make them only report."""

    name: str
    runs: Callable[[Mapping[str, str]], Iterable[tuple[str, ...] | Selected]]
    environment: bool = False
    advisory: Callable[[Mapping[str, str]], str] | None = None
    after: str = ""


ENVIRONMENT_INPUT = "$"
# The step's `uses:` for environment-configured actions: its version decides which linters run.
USES_INPUT = "@uses"


def action_repository(uses: str) -> str:
    """What `uses` names, lowercased and without its `@ref` or image `:tag`."""
    found = uses.partition("@")[0].lower()
    if found.startswith("docker://"):
        image, colon, tag = found.rpartition(":")
        return image if colon and "/" not in tag and image != "docker" else found
    return found


def action_commands(
    step: ActionStep, actions: Iterable[Action], earlier: Iterable[ActionStep] = ()
) -> Iterator[Command | Unknown]:
    """The commands the `step` runs per the matching actions, in its `working-directory`; a `cd` moves the rest.
    `earlier` are its job's steps before it."""
    repository = action_repository(step.uses)
    for action in actions:
        if action.name.lower() == repository:
            inputs = {**_inputs_before(action.after, earlier), **step.inputs}
            if action.environment:
                variables = {f"{ENVIRONMENT_INPUT}{name}": value for name, value in step.env.items()}
                inputs = {**inputs, **variables, USES_INPUT: step.uses}
            advisory = step.advisory or (action.advisory(inputs) if action.advisory is not None else "")
            try:
                runs = tuple(action.runs(inputs))
            except (ShellSyntaxError, UnreadableInput) as error:
                split = isinstance(error, ShellSyntaxError)
                reason = f"its inputs do not split into words: {error}" if split else str(error)
                yield Unknown(origin=step.origin, subject=f"the action {step.uses}", reason=reason)
                continue
            yield from _step_commands(step, runs, advisory)


def _inputs_before(action: str, earlier: Iterable[ActionStep]) -> dict[str, str]:
    """The inputs of the last of the `earlier` steps that uses `action`, each as `<input>@<action>`."""
    found: Mapping[str, str] = {}
    for step in earlier:
        if action_repository(step.uses) == action:
            found = step.inputs
    return {f"{name}@{action}": value for name, value in found.items()}


def _step_commands(step: ActionStep, runs: Iterable[tuple[str, ...] | Selected], advisory: str) -> Iterator[Command]:
    """An action's `runs` as commands, starting in the step's `working-directory`."""
    folders = _Folders(step.inputs.get("working-directory") or None)
    for run in runs:
        directory = folders.current
        selected = run if isinstance(run, Selected) else Selected(run)
        yield Command(
            origin=step.origin,
            job=step.job,
            argv=selected.argv,
            included=selected.included,
            excluded=selected.excluded,
            line=f"uses: {step.uses}",
            env=step.env,  # the action runs with the step's environment (cibuildwheel's CIBW_TEST_COMMAND)
            directory=directory,
            condition=step.condition,
            requires=step.requires,
            advisory=advisory,
        )
        folders = folders.after(selected.argv)


def script_facts(
    script: str,
    *,
    job: str,
    origin: Origin,
    env: Mapping[str, str] = NOTHING,
    directory: str | None = None,
    condition: str | None = None,
    opaque: re.Pattern[str] | None = None,
    via: tuple[Origin, ...] = (),
    dialect: Dialect = POSIX,
    whole: bool = False,
    shell: Shell | None = None,
    followed: bool = False,
    arguments: tuple[str, ...] | None = None,
    contained: bool = False,
    runner: Mapping[str, str] = NOTHING,
    session: str = "",
) -> Iterator[Fact]:
    """The commands of a shell script a job runs: see `split_script`, `Script.whole`, `masked`, `Command.shell`."""
    seen = _seen_assigned(script, whole or not via, dialect=dialect)
    job_env = _JobEnv(job, env, contained or CONTAINER in env, assigned(script))
    values = _values(script, runner, job_env, dialect, opaque, arguments)  # pragma: no mutate (opaque: `_values`)
    command = partial(Command, job=job, condition=condition, via=via, shell=session)
    yield from _beside_commands(split := list(_split_once(script, opaque, dialect)), script, origin, job, session)
    for found, advisory, here in _with_directories(_judged(split, shell, followed), directory, values, job_env):
        reached = values.get(found.span) if found.span else None  # pragma: no mutate (values has no None key)
        where = replace(origin, span=found.span) if whole else origin
        made = replace(_split(command, found, where, reached), directory=here, advisory=advisory)
        yield from _variants(made, env, found, _set_here(reached, runner.keys() - job_env.written), seen)


def _beside_commands(
    split: list[ShellCommand | Unsplittable], script: str, origin: Origin, job: str, session: str
) -> Iterator[Fact]:
    """What a script records besides its commands: the functions it defines, when later scripts share its POSIX shell
    (`session`, #804), and what of it is not read (`_unread`)."""
    if session and defined_functions(script):
        yield ShellFunctions(origin=origin, job=job, shell=session, script=script)
    yield from _unread(split, origin)


def _values(
    script: str,
    runner: Mapping[str, str],
    job_env: _JobEnv,
    dialect: Dialect,
    opaque: re.Pattern[str] | None,
    arguments: tuple[str, ...] | None,
) -> Mapping[Span, Mapping[str, Values]]:
    """What the variables of a POSIX shell script hold at each command (`values_at`), with what the runner and the job
    set (a test reads what the job leaves unset as ""); nothing for other dialects. The values read opaque text (`${{`)
    as unknown with or without `opaque`."""
    if dialect is not POSIX:
        return {}
    given = {**runner, **job_env.env}
    # Not mutated (opaque): see above.
    return values_at(script, given, opaque=opaque, arguments=arguments, unset=job_env.outside)  # pragma: no mutate


def _set_here(reached: Mapping[str, Values] | None, hidden: Iterable[str]) -> Mapping[str, Values] | None:
    """The values `reached` where a command runs, without the `hidden` ones: what only the job's runner sets settles
    the script's tests as the job's `env` does, and is no part of a command's environment."""
    return reached and {name: value for name, value in reached.items() if name not in hidden}


@dataclass(frozen=True, slots=True)
class _JobEnv:
    """What a job sets for its script: its environment, whether it runs in a container (whose image may set any
    variable), and what the script sets. What its runner sets is `runner_values`."""

    job: str
    env: Mapping[str, str]
    contained: bool
    written: frozenset[str]

    def outside(self, name: str) -> bool:
        """Whether the job leaves `name` unset when the script has not set it."""
        return _leaves_unset(self.job, self.contained, self.env, name)

    def unset(self, name: str) -> bool:
        """Whether `name` is unset: the job leaves it so, and the script never sets it."""
        return self.outside(name) and name not in self.written


def _with_directories(
    judged: Iterable[tuple[ShellCommand | Unsplittable, str]],
    directory: str | None,
    values: Mapping[Span, Mapping[str, Values]],
    job_env: _JobEnv,
) -> Iterator[tuple[ShellCommand, str, str | None]]:
    """Each command the job may run, with why it cannot fail the script and the directory it runs in."""
    folders = _Folders(directory)
    for found, advisory in judged:
        if not isinstance(found, ShellCommand) or _ruled_out(found.guards, values, job_env.outside):
            continue  # in a branch a test the job settles rules out (`if [ -n "$UNSET" ]`)
        moved = folders.after(found.argv, job_env.contained, job_env.unset)
        # A `cd` in a command substitution (`$(cd "$DIR" && pwd)`) runs in a subshell: the script stays put.
        folders = folders if found.nested else moved
        yield found, advisory, moved.current


@functools.lru_cache(maxsize=256)
def _split_once(
    script: str, opaque: re.Pattern[str] | None, dialect: Dialect
) -> tuple[ShellCommand | Unsplittable, ...]:
    """`split_script`, once per script: a matrix runs the same script in each combination."""
    return tuple(split_script(script, opaque, dialect=dialect))


def _variants(
    made: Command, env: Mapping[str, str], found: ShellCommand, reached: Mapping[str, Values] | None, seen: Seen
) -> Iterator[Fact]:
    """The command in each environment it may run in, and any unknown about its program."""
    for environment in _environments(env, found, reached):
        yield from _with_program(replace(made, env=environment), seen)


def _with_arguments(argv: tuple[str, ...], reached: Mapping[str, Values] | None) -> tuple[str, ...]:
    """`argv` with `"$@"` replaced, where the script's arguments are known (see `shell_values.ARGUMENTS`)."""
    known = (reached or {}).get(ARGUMENTS)
    if not known or len(known) != 1 or not any(word in _ALL_ARGUMENTS for word in argv):
        return argv
    given = tuple(word for word in min(known).split(ARGUMENT_SEPARATOR) if word)
    return tuple(found for word in argv for found in (given if word in _ALL_ARGUMENTS else (word,)))


# `"$@"`: the script's arguments, one word each.
_ALL_ARGUMENTS = frozenset({"$@", "${@}"})


def _environments(
    env: Mapping[str, str], found: ShellCommand, reached: Mapping[str, Values] | None
) -> Iterator[dict[str, str]]:
    """The environments a script's command may run in: the given env, the variables' values there, and its own
    assignments.

    A variable with several values the command names (`"${RUNTIME}" run`: docker or podman) yields one environment
    each, up to `MOST_VALUES`. Variables with unknown values, or several values the command does not name, are left
    out."""
    if reached is None:
        yield {**env, **dict(found.env)}
        return
    reached = {name: value for name, value in reached.items() if name != ARGUMENTS}
    single = {name: min(value) for name, value in reached.items() if value is not None and len(value) == 1}
    several, choices = _choices(reached, found.argv)
    kept = {name: value for name, value in env.items() if name not in reached}
    for chosen in product(*choices):
        yield {**kept, **single, **dict(zip(several, chosen, strict=True)), **dict(found.env)}


def _choices(reached: Mapping[str, Values], argv: tuple[str, ...]) -> tuple[list[str], list[list[str]]]:
    """Multi-valued variables `argv` names, with their values; none past `MOST_VALUES` combinations."""
    named = {name for word in argv for pair in SHELL.pattern.findall(word) for name in pair if name}
    several = sorted(name for name, value in reached.items() if value and len(value) > 1 and name in named)
    choices = [sorted(reached[name] or ()) for name in several]
    return ([], []) if prod(map(len, choices)) > MOST_VALUES else (several, choices)


def _split(
    command: Callable[..., Command], found: ShellCommand, origin: Origin, reached: Mapping[str, Values] | None
) -> Command:
    """A `Command` from a split shell command, with `"$@"` filled in where `reached` knows it."""
    argv = _with_arguments(found.argv, reached)
    return command(origin=origin, argv=argv, line=found.line, piped=found.piped)


def _unread(split: list[ShellCommand | Unsplittable], origin: Origin) -> Iterator[Fact]:
    """What the parser could not read in a script: a note if read in part (the limit may be the parser's), unknown
    if nothing could be read."""
    problems = [found for found in split if isinstance(found, Unsplittable)]
    if problems and len(problems) == len(split):
        reasons = "; ".join(map(_placed, problems))
        yield Unknown(origin=origin, subject="the script", reason=f"nothing in it could be read: {reasons}")
        return
    for found in problems:
        yield PartlyRead(origin=origin, subject=f"the command {found.line!r}", reason=_placed(found))


def _placed(found: Unsplittable) -> str:
    """Why and where a script could not be read: `No closing quotation at 2:6`."""
    return f"{found.reason} at {found.span}" if found.span is not None else found.reason


def _judged(
    split: list[ShellCommand | Unsplittable], shell: Shell | None, followed: bool
) -> Iterator[tuple[ShellCommand | Unsplittable, str]]:
    """Each command with why its failure cannot fail the script in `shell` (see `masked`); "" if it can or unknown."""
    commands = [found for found in split if isinstance(found, ShellCommand)]
    reasons = iter(masked(commands, shell, followed=followed) if shell is not None else [""] * len(commands))
    return ((found, next(reasons) if isinstance(found, ShellCommand) else "") for found in split)


def advised(facts: Iterable[Fact], advisory: str) -> Iterator[Fact]:
    """`facts` with their commands marked `advisory` (see `Command.advisory`), if set. What could not be read under a
    command that cannot gate (a scheduled workflow's script) hides no gate (docs/rules.md section 6). A command whose
    status the script masks (`|| true`) keeps that reason when the job only runs late: it fails nothing, late or not."""
    late = advisory.startswith((AFTER_MERGE, ON_LABEL))
    for fact in facts:
        if advisory and isinstance(fact, Unknown):
            yield no_gate(fact)
        elif not advisory or not isinstance(fact, Command):
            yield fact
        elif late and fact.advisory and fact.advisory not in TESTED:
            # Its own reason first, then when it runs, which ci-present reads (#917).
            yield replace(fact, advisory=f"{fact.advisory}; {advisory}")
        else:
            yield replace(fact, advisory=advisory)


type Seen = frozenset[str] | None


def _seen_assigned(script: str, whole: bool, *, dialect: Dialect) -> Seen:
    """The variables a whole POSIX script that sources no other file sets; None otherwise (not all are seen)."""
    return assigned(script) if whole and dialect is POSIX and not opens_files(script) else None


def _with_program(command: Command, assigned: frozenset[str] | None) -> Iterator[Fact]:
    """The command, plus an unknown when its program name is an expression or a variable nobody is seen to set.

    A variable only in the directory (`${HOME}/bin/tool`) still names the program. `assigned` is None when the script
    is not seen whole; then unset variables are not reported."""
    yield command
    argv = resolved(command)
    if argv and _EXPRESSION_NAME.fullmatch(re.split(r"[/\\](?![^{]*\}\})", argv[0])[-1]):
        reason = f"its program is the expression {argv[0]}, whose value is not known"
        subject = f"the command {command.line!r}"
        yield Unknown(origin=command.origin, subject=subject, reason=reason, languages=_given_languages(argv[1:]))
        return
    if assigned is None or not argv:
        return
    # Whatever it is, an option that stops any tool (`"$CC" --version`) means it checks nothing.
    if option_reason(command.words, policy_tables.load("inert_commands")["options"]):
        return
    # A variable the job sets counts even if its value is unreadable; `$0` is the script itself.
    name = PurePosixPath(argv[0]).name
    unset = [
        reference.written
        for reference in SHELL.parse(name).references
        if reference.name.removesuffix(ARRAY) not in {*assigned, *command.env, *_SHELL_SET}
    ]
    if unset:
        named = "is the variable" if unset[0] == name else "is named by the variable"
        reason = f"its program {named} {unset[0]}, which nothing the job runs is seen to set"
        yield Unknown(origin=command.origin, subject=f"the command {command.line!r}", reason=reason)


def _given_languages(words: Iterable[str]) -> frozenset[str]:
    """The languages of the source files a command is given (`$CXX a.cpp b.cpp`): an unknown program given only those
    files can only check them (docs/rules.md section 6). Empty when it is given none, or a folder."""
    from emptyproof.facts.structure import source_languages  # structure imports this module

    language_of = source_languages()
    given = [word for word in words if not word.startswith("-")]
    found = {language_of(word) for word in given}
    files = {word for word in given if "." in PurePosixPath(word).name}
    if not files or None in {language_of(word) for word in files}:
        return frozenset()
    return frozenset(language for language in found if language is not None)


# A program name that is wholly an expression (`${{ matrix.runs.test }}`).
_EXPRESSION_NAME = re.compile(r"\$\{\{[^{}]*\}\}")
# `$NAME` and `${NAME}` in a command's words.
# Variables the shell sets itself.
_SHELL_SET = frozenset({"0", "_", "BASH", "SHELL"})


# The variables of the project's checkout.
WORKSPACES = frozenset({"$GITHUB_WORKSPACE", "${GITHUB_WORKSPACE}", "$CI_PROJECT_DIR", "${CI_PROJECT_DIR}"})


# A leading default expansion (`${BUILD_WORKSPACE:-.}/build`).
_DEFAULTED = re.compile(r"^\$\{([A-Za-z_]\w*):?-([^}$`]*)\}")


_RUNNER = policy_tables.load("runner_environment")


def runner_values(provider: str, os: str) -> dict[str, str]:
    """What `provider`'s runner of `os` sets a variable to that names its OS (`RUNNER_OS`, upstream #766): none when
    the job's OS is not known."""
    by_os = _RUNNER["providers"].get(provider, {}).get("by_os", {})
    return {name: values[os] for name, values in by_os.items() if os in values}


def _from_runner(name: str) -> bool:
    """Whether a GitHub-hosted runner sets `name` in every job (`policy/runner_environment.toml`)."""
    return name in _RUNNER["names"] or name.startswith(tuple(_RUNNER["prefixes"]))


# What a variable holds where a command runs, when not text: unset, or not known.
UNSET, UNSETTLED = None, object()


def _leaves_unset(job: str, contained: bool, env: Mapping[str, str], name: str) -> bool:
    """Whether job `job` leaves `name` unset when its script does not set it: a GitHub job's environment is all it
    sets (upstream #361), but not in a container, whose image may set any (#830)."""
    return job.startswith(GITHUB_WORKFLOWS) and not contained and name not in env and not _from_runner(name)


def variable(command: Command, name: str, facts: Facts) -> object:
    """`name`'s value where `command` runs: as its job and script set it, or as its CI provider documents it always
    (`CI`); `UNSET` when the job leaves it unset (see `_leaves_unset`), else `UNSETTLED`."""
    jobs = list(facts.where(CiJob, id=command.job))
    providers = _RUNNER["providers"]
    documented: Mapping[str, str] = next(
        (providers[job.provider]["values"] for job in jobs if job.provider in providers), {}
    )
    value = command.env.get(name, documented.get(name))
    if value is not None:
        return UNSETTLED if "$" in value else value
    contained = CONTAINER in command.env or any(job.image is not None for job in jobs)
    return UNSET if _leaves_unset(command.job, contained, command.env, name) else UNSETTLED


def _ruled_out(
    guards: tuple[Guard, ...],
    values: Mapping[Span, Mapping[str, Values]],
    outside: Callable[[str], bool],
) -> bool:
    """Whether a test a command's branch needs certainly goes the other way (ground-truth rule, 2026-12-07)."""

    def lookup(known: Mapping[str, Values] | None) -> Callable[[str], Values]:
        """A variable's values where a test is: as the script and the job set them, "" for one neither sets."""

        def found(name: str) -> Values:
            if known is None:
                return None
            if name in known:
                return known[name]
            return None if name == ARGUMENTS or OPENED in known or not outside(name) else frozenset({""})

        return found

    return any(
        (found := test_holds(words, lookup(values.get(span)))) is not None and found != needed
        for words, needed, span in guards
    )


def _changed(directory: str | None, target: str, *, contained: bool, unset: Callable[[str], bool]) -> str | None:
    """The directory after `cd target` (or `pushd target`) runs, for the rest of the script.

    A variable directory (`cd $BUILD_DIR`) is kept as written; it is usually the project's build tree. Home paths are
    `OUTSIDE`, and absolute ones are kept, outside the project too (a build tree the project configures there is its,
    see `facts.tools`), except in a container (`contained`), where they are the container's (`IN_CONTAINER`)."""
    if (defaulted := _DEFAULTED.match(target)) and unset(defaulted[1]):
        target = defaulted[2] + target[defaulted.end() :]
    target = target.rstrip("/") or target[:1] or "."  # `cd /` is the root; `cd ""` stays
    if target.startswith("/"):
        # An empty folder starts with no `$(container)`, as None's default does not.
        container = IN_CONTAINER if contained or (directory or "").startswith(IN_CONTAINER) else ""  # pragma: no mutate
        return f"{container}{posixpath.normpath(target)}"
    if target.partition("/")[0] in WORKSPACES:
        return posixpath.normpath(target.partition("/")[2])
    if target.startswith(("$HOME", "${HOME}", "~")):
        return OUTSIDE
    if target.startswith("$"):
        return target
    return joined(directory, target)


# `cd`'s options before its folder (`cd -P dir`).
_CD_OPTION = re.compile(r"-[LPe@]+")


@dataclass(frozen=True, slots=True)
class _Folders:
    """Where a script is: its folder, the one before it if any (`cd -`), and the folders `pushd` left (`popd`)."""

    current: str | None
    previous: tuple[str | None, ...] = ()
    pushed: tuple[str | None, ...] = ()

    def after(
        self, argv: tuple[str, ...], contained: bool = False, unset: Callable[[str], bool] = lambda _name: False
    ) -> _Folders:
        """Where the script is after `argv` runs: `cd`, `pushd` and `popd` move it (#827)."""
        if not argv:  # an assignment alone (`X=$(…)`)
            return self
        name, words = argv[0], list(argv[1:])
        if name == "popd":
            return _Folders(self.pushed[-1], (self.current,), self.pushed[:-1]) if self.pushed else self
        while name == "cd" and words and _CD_OPTION.fullmatch(words[0]):
            words.pop(0)
        if name == "cd" and words == ["-"]:
            return _Folders(self.previous[0], (self.current,), self.pushed) if self.previous else self
        if words[:1] == ["--"]:
            words.pop(0)
        if name not in ("cd", "pushd") or len(words) != 1:
            return self
        moved = _changed(self.current, words[0], contained=contained, unset=unset)
        return _Folders(moved, (self.current,), (*self.pushed, self.current) if name == "pushd" else self.pushed)


# The directory of a command run outside the project (`cd /tmp`).
OUTSIDE = "/"
# The variable a container launcher (`docker run`) sets for its command, as podman does (`container=podman`). The
# command runs where the launcher does, but an absolute `cd` goes to `$(container)/path`: unknown content that may be
# the project, so treated like a variable directory whose runs cover the project, heuristically.
CONTAINER = "container"
IN_CONTAINER = "$(container)"


MOST_WRITTEN: int = policy_tables.load("limits")["conditions"]["most_written"]


def requirements(condition: Condition) -> str:
    """What `condition` requires beyond build dimensions (`$(X) == true`): "" if some build needs nothing, else the
    ways it may hold, joined."""
    ways = disjuncts(condition)
    if any(way.unconditional for way in ways):
        return ""
    written = sorted({" and ".join(sorted(way)) for way in _absorbed([frozenset(way.requires) for way in ways])})
    if len(written) <= MOST_WRITTEN:
        return " or ".join(written)
    # Past the limit only the first way is written, and the others counted.
    return f"{written[0]} (or {len(written) - 1} other combinations of these conditions)"


def _absorbed(ways: list[frozenset[str]]) -> list[frozenset[str]]:
    """`ways` without each "NOT X" that another way already covers with X in its place, so the text does not depend on
    the order the requirements were first met ("A or B and NOT A" and "B or A and NOT B" are both "A or B")."""
    simpler = list(ways)
    for index, first in enumerate(simpler):
        way = first
        for literal in sorted(found for found in way if found.startswith(NOT)):
            flipped = way - {literal} | {literal.removeprefix(NOT)}
            if any(other <= flipped for at, other in enumerate(simpler) if at != index):
                simpler[index] = way = way - {literal}
    return simpler


def _joined(*requirements: str) -> str:
    return " and ".join(found for found in requirements if found)


def required(facts: Iterable[Fact], requires: str) -> Iterator[Fact]:
    """`facts`, with each command and action step also requiring `requires` (see `Command.requires`)."""
    for fact in facts:
        yield (
            replace(fact, requires=_joined(fact.requires, requires))
            if isinstance(fact, (Command, ActionStep))
            else fact
        )


def _children(
    command: Command,
    expansion: Script | Invocation | Launched | Unknown,
    requires: str,
    runner: Mapping[str, str],
) -> Iterator[Fact]:
    via = (*command.via, command.origin)
    if isinstance(expansion, Unknown):
        yield expansion
    elif isinstance(expansion, (Invocation, Launched)):
        found = expansion if isinstance(expansion, Invocation) else command
        yield Command(
            origin=found.origin,
            job=command.job,
            argv=expansion.argv,
            line=found.line,
            env={**command.env, **expansion.env} if isinstance(expansion, Launched) else command.env,
            directory=_moved(command, expansion),
            condition=command.condition,
            requires=requires,
            advisory=command.advisory,
            via=via,
            fed=expansion.fed if isinstance(expansion, Launched) else None,
            excluded=(selected := _selected(command, expansion))[0],
            included=selected[1],
        )
    else:
        yield from _script_children(command, expansion, via, requires, runner)


def _moved(command: Command, expansion: Invocation | Launched) -> str | None:
    """The folder a command another runs runs in: the launcher's, or the one a launcher moves to (#967)."""
    moved = expansion.directory if isinstance(expansion, Launched) else None
    return joined(command.directory, moved) if moved else command.directory


def _script_children(
    command: Command, script: Script, via: tuple[Origin, ...], requires: str, runner: Mapping[str, str]
) -> Iterator[Fact]:
    commands = script_facts(
        script.text,
        job=command.job,
        origin=script.origin,
        env=command.env,
        directory=script.directory or command.directory,
        condition=command.condition,
        opaque=script.opaque,
        via=via,
        whole=script.whole,
        shell=script.shell,
        dialect=script.dialect,
        arguments=script.arguments,
        runner=runner,
    )
    excluded, included = _selected(command, script)
    commands = (
        replace(fact, excluded=excluded, included=included) if isinstance(fact, Command) else fact for fact in commands
    )
    yield from required(advised(commands, command.advisory or script.advisory), requires)


def _selected(command: Command, expansion: Script | Invocation | Launched) -> tuple[Selection, Selection]:
    """(excluded, included) for what `command` runs: both its own and the expansion's (a pre-commit hook's `exclude:`
    and `files:`). The expansion's included files replace the command's."""
    if isinstance(expansion, Launched):
        return command.excluded, command.included
    return (*command.excluded, *expansion.excluded), expansion.included or command.included


def inside(context: Context, directory: str | None) -> bool:
    """Whether `directory` is in the project (elsewhere, definitions are not the project's)."""
    if directory in (None, "", "."):
        return True
    if directory.startswith(("/", "..", "$")):
        return False
    return (context.project.root / directory).is_dir()


class Functions(dict[str, "Script"]):
    """The functions one shell has: each name's body, as a script to run where it is called (#804). The scripts a
    shell sources and the functions it calls share it; a new shell starts with none. It follows `SHELL_CALLS` calls
    at most, so functions that each call the next twice cannot double the work with every level."""

    __slots__ = ("followed",)

    def __init__(self) -> None:
        super().__init__()
        self.followed = 0

    def follows(self, calls: int) -> bool:
        """Whether `calls` more are followed; they are counted."""
        self.followed += calls
        return self.followed <= SHELL_CALLS


_CALLS_REASON = f"its shell's function calls are followed {SHELL_CALLS} times at most"


def expand_command(
    command: Command,
    context: Context,
    expanders: Iterable[CommandExpander],
    where: Condition = ALWAYS,
    runner: Mapping[str, str] = NOTHING,
    required: str | None = None,
    functions: Functions | None = None,
) -> Iterator[Fact]:
    """What `command` runs in the builds `where` names, depth first, through every expander that recognises it, or
    the body of the shell function in `functions` it calls.

    Each result requires `required` plus what its builds require (a makefile conditional). Outside the project, only
    `anywhere` expanders apply. `runner` is what the job's runner sets (see `runner_values`)."""
    here = inside(context, command.directory)
    required = command.requires if required is None else required
    expanders = tuple(expanders)
    found = _Expanding(context, expanders, runner, required, Functions() if functions is None else functions)
    if (body := called(command, found.functions)) is not None:
        yield from found.calls(command, [body], where)
        return
    yield from found.calls(command, list(_may_call(command, found.functions)), where)
    for expander in (one for one in expanders if here or one.anywhere):
        try:
            expansions = list(expander.expand(command, context) or ())
        except ShellSyntaxError as error:
            reason = f"what it runs does not split into words: {error}"
            yield Unknown(origin=command.origin, subject=f"the command {command.line!r}", reason=reason)
            continue
        yield from found.children(command, expansions, where, shared=_sources(command))


@dataclass(frozen=True, slots=True)
class _Expanding:
    """What `expand_command` passes down to what a command runs."""

    context: Context
    expanders: tuple[CommandExpander, ...]
    runner: Mapping[str, str]
    required: str
    functions: Functions

    def calls(self, command: Command, bodies: list[Script], where: Condition) -> Iterator[Fact]:
        """What the function `bodies` that `command` calls run, in its shell, within the shell's budget of calls; past
        it, the call is noted as not followed."""
        if not bodies:
            return
        if self.functions.follows(len(bodies)):
            yield from self.children(command, list(bodies), where, shared=True)
        else:
            yield Unknown(origin=command.origin, subject=f"the command {command.line!r}", reason=_CALLS_REASON)

    def children(
        self, command: Command, expansions: list[Expansion], where: Condition, *, shared: bool
    ) -> Iterator[Fact]:
        """What `expansions` of `command` run. A sourced script or a called function runs in the same shell
        (`shared`): it has its functions, and a sourced script's definitions join them."""
        for expansion, held in _followed(command, expansions, where):
            functions = self.functions if shared else Functions()
            if shared and isinstance(expansion, Script) and _sources(command):
                functions.update(_defined(expansion))
            for child in _children(command, expansion, _joined(self.required, requirements(held)), self.runner):
                calls = isinstance(child, Command) and called(child, functions) is not None
                if not calls:
                    yield child
                if isinstance(child, Command):
                    yield from expand_command(
                        child, self.context, self.expanders, held, self.runner, self.required, functions
                    )


def called(command: Command, functions: Mapping[str, Script]) -> Script | None:
    """The body of the shell function `command` calls, if `functions` has it."""
    argv = resolved(command)
    return functions.get(argv[0]) if argv else None


def _may_call(command: Command, functions: Mapping[str, Script]) -> Iterator[Script]:
    """The bodies of the functions `command` may run without calling one by name: those its words name, for what is
    not followed (`trap f EXIT`, `time f`, `export -f f`); every one, when its command is named only at run time
    (`"$@"`, `"cmd_$1"`). A body never runs itself again (`_followed`), so following ends."""
    argv = resolved(command)
    if any("$" in word for word in argv[:1]):
        yield from functions.values()
    else:
        yield from (functions[word] for word in dict.fromkeys(argv[1:]) if word in functions)


def _sources(command: Command) -> bool:
    """Whether `command` sources a script (`. lib.sh`, `source lib.sh`), which runs in the caller's shell."""
    return resolved(command)[:1] in ((".",), ("source",))


def _recorded(fact: ShellFunctions) -> Script:
    """The script whose functions `fact` records for its shell."""
    return Script(text=fact.script, origin=fact.origin)


def _defined(script: Script) -> dict[str, Script]:
    """The functions a sourced script defines, each body a script placed at its definition."""
    if script.dialect is not POSIX:
        return {}
    return {
        name: Script(text=found.body, origin=replace(script.origin, span=found.span))
        for name, found in defined_functions(script.text).items()
    }


def _followed(
    command: Command, expansions: list[Expansion], where: Condition
) -> Iterator[tuple[Script | Invocation | Launched | Unknown, Condition]]:
    """The expansions to follow, each with its builds.

    None if a definition would run itself again. Skips expansions holding in no build of `where`, and launched commands
    no shorter than the launcher's words as run, variables expanded (so launching ends)."""
    held = [
        (found.expansion, both(where, found.when)) if isinstance(found, Only) else (found, where)
        for found in expansions
    ]
    chain = (*command.via, command.origin)
    definitions = (found for found, _ in held if isinstance(found, (Script, Invocation)))
    if any(found.origin in chain for found in definitions if not (isinstance(found, Script) and found.inline)):
        return
    for found, when in held:
        if when and (not isinstance(found, Launched) or len(found.argv) < len(resolved(command))):
            yield found, when


def _platform(job: CiJob) -> Condition:
    """The builds a job runs: its runner's platform, or any if unknown."""
    return only("platforms", [job.os]) if job.os in DIMENSIONS["platforms"] else ALWAYS


# Where a command of no known job runs: on any platform, with nothing known of its runner.
_ANY_RUNNER: tuple[Condition, Mapping[str, str]] = (ALWAYS, NOTHING)


# The pull request's code, as a ref or sha a step checks out (rules section 5).
CHANGE_REF = re.compile(
    r"github\.event\.pull_request\.(?:head\.(?:sha|ref)|merge_commit_sha)|github\.head_ref"
    r"|\bpull/(?:\$\{\{[^}]*\}\}|\$\{?\w+\}?|[\w.-]+)/(?:head|merge)\b"
)
# The change a run is for: the pull request's code, or the commit pushed (`github.sha`, `$GITHUB_SHA`).
_THE_CHANGE = re.compile(rf"{CHANGE_REF.pattern}|\bgithub\.sha\b|\$\{{?GITHUB_SHA\b")


def _clone(command: Command) -> str | None:
    """The folder outside the workspace where `command` checks the change out by git: the project's code is there
    (docs/rules.md, G3, #771)."""
    folder = command.directory
    if folder is None or not folder.startswith("/") or folder == OUTSIDE:  # OUTSIDE, a folder not known, is no clone
        return None
    fetches = command.argv[:2] in (("git", "fetch"), ("git", "checkout"))
    return folder if fetches and _THE_CHANGE.search(" ".join(command.argv)) else None


def _in_clones(fact: Command, clones: set[str]) -> Command:
    """`fact`, if it runs in one of `clones`, placed in the project where its folder is."""
    if not (folder := fact.directory):
        return fact
    clone = next((found for found in clones if (folder + "/").startswith(found + "/")), None)
    return fact if clone is None else replace(fact, directory=posixpath.relpath(folder, clone))


def expanded(
    facts: Iterable[Fact], context: Context, expanders: Iterable[CommandExpander], actions: Iterable[Action] = ()
) -> Iterator[Fact]:
    """`facts`, each command and action step followed by what it runs, placed at its position in the YAML file."""
    placed = Placed(lambda path: context.project.read_text(path) if context.project.exists(path) else None)
    yield from map(placed.fact, _expanded(facts, context, tuple(expanders), tuple(actions)))


def _expanded(
    facts: Iterable[Fact], context: Context, expanders: tuple[CommandExpander, ...], actions: tuple[Action, ...]
) -> Iterator[Fact]:
    runners: dict[str, tuple[Condition, Mapping[str, str]]] = {}  # each job's platform, and what its runner sets
    working: set[str] = set()  # the jobs that run a command
    unread: list[ActionStep] = []  # the steps whose action the validator does not know
    earlier: dict[str, list[ActionStep]] = {}  # each job's action steps so far
    clones: dict[str, set[str]] = {}  # each job's folders where it checks the change out
    shells: dict[tuple[str, Origin | str], Functions] = {}  # each shell's functions (see `_command_runs`)
    for given in facts:
        fact = _placed_in_clone(given, clones.setdefault(given.job, set())) if isinstance(given, Command) else given
        if not isinstance(fact, Command):
            yield fact
        if isinstance(fact, CiJob):
            runners[fact.id] = (_platform(fact), runner_values(fact.provider, fact.os))
        elif isinstance(fact, ShellFunctions):
            shells.setdefault((fact.job, fact.shell), Functions()).update(_defined(_recorded(fact)))
        elif isinstance(fact, Command):
            working.add(fact.job)
            runs = _command_runs(fact, context, expanders, runners.get(fact.job, _ANY_RUNNER), shells)
            yield from _placed_in_clones(runs, clones[fact.job])
        elif isinstance(fact, ActionStep):
            unread += [fact] if _may_gate_unread(fact) else []
            runner = runners.get(fact.job, _ANY_RUNNER)
            for found in _action_step_commands(fact, actions, unread, earlier.setdefault(fact.job, [])):
                yield found
                if isinstance(found, Command):
                    working.add(fact.job)
                    yield from _of_job(expand_command(found, context, expanders, *runner), fact.job)
    yield from (_unread_action(step) for step in unread if step.job not in working)


def _command_runs(
    command: Command,
    context: Context,
    expanders: tuple[CommandExpander, ...],
    runner: tuple[Condition, Mapping[str, str]],
    shells: dict[tuple[str, Origin | str], Functions],
) -> Iterator[Fact]:
    """A job's command, then what it runs (see `expand_command`). A call to a function its shell has (`shells`, by job
    and `Command.shell`, else by step) is not a command of its own, only its body's (#804)."""
    # Without a named shell, the step's: its commands share its origin.
    functions = shells.setdefault((command.job, command.shell or command.origin), Functions())
    if called(command, functions) is None:
        yield command
    yield from _of_job(expand_command(command, context, expanders, *runner, None, functions), command.job)


def _placed_in_clone(command: Command, clones: set[str]) -> Command:
    """`command`, placed in the project if it runs in one of `clones`; a command checking the change out adds its
    folder."""
    if (clone := _clone(command)) is not None:
        clones.add(clone)
    return _in_clones(command, clones)


def _placed_in_clones(found: Iterable[Fact], clones: set[str]) -> Iterator[Fact]:
    """`found`, each command placed as `_placed_in_clone` does."""
    for fact in found:
        yield _placed_in_clone(fact, clones) if isinstance(fact, Command) else fact


def _action_step_commands(
    step: ActionStep, actions: tuple[Action, ...], unread: list[ActionStep], earlier: list[ActionStep]
) -> tuple[Fact, ...]:
    """What an action step runs: its action's or script's commands, else those its inputs give an unread action (which
    is then dropped from `unread`). The step joins its job's `earlier` ones."""
    found: tuple[Fact, ...] = tuple(action_commands(step, actions, earlier)) or tuple(_script_commands(step))
    earlier.append(step)
    if not found and unread and unread[-1] is step:
        found = tuple(_input_commands(step))
        if found:
            unread.pop()  # its commands are read; only whether their failure fails the step is not
    return found


def _of_job(found: Iterable[Fact], job: str) -> Iterator[Fact]:
    """`found`, each unknown in it marked with the job whose commands led to it."""
    for fact in found:
        yield replace(fact, job=job) if isinstance(fact, Unknown) and not fact.job else fact


def _script_commands(step: ActionStep) -> Iterator[Command]:
    """The programs a listed action's script starts with literal words (`exec.exec('git', ['rev-parse'])`), each
    in the step's `working-directory`."""
    from emptyproof.ci.inert_actions import script_calls  # the ci package reads the profiles

    requires = "the script fails the step when the program fails"
    directory = step.inputs.get("working-directory") or None
    for call in script_calls(action_repository(step.uses), step.inputs) or ():
        yield Command(
            origin=step.origin,
            job=step.job,
            argv=call.argv,
            line=call.line,
            env=step.env,
            directory=directory,
            condition=step.condition,
            requires=step.requires or ("" if call.checked else requires),
            advisory=step.advisory,
        )


def _input_commands(step: ActionStep) -> Iterator[Command]:
    """An unread action's inputs that are command lines (`cmd1: npx nx format:check`), as commands that run only if
    the action fails the step when they fail: each tool they run is unknown, other tools stay judged (upstream #587)."""
    starts = frozenset(policy_tables.load("command_lines")["command_starts"])
    requires = f"{step.uses.split('@')[0]} fails the step when it fails (its action.yml is not read)"
    for value in step.inputs.values():
        line = str(value).strip()
        if "\n" in line or not line.split()[:1] or line.split()[0] not in starts:
            continue
        try:
            argv = split_words(line)
        except ShellSyntaxError:
            continue
        yield Command(origin=step.origin, job=step.job, argv=argv, line=line, env=step.env, requires=requires)


def _unread_action(step: ActionStep) -> Unknown:
    """An unknown for a job whose only work is an unknown remote action, which may run any tool (upstream #273).

    The reason says what the project can do (upstream #478). Actions the validator should know go in its tables
    (see `policy/inert_actions.toml`)."""
    reason = "its action.yml is not read: run with --fetch, or run the tool it runs in a plain `run:` step"
    return Unknown(origin=step.origin, subject=f"the action {step.uses}", reason=reason, hides="commands")


# Another repository's action or reusable workflow, `owner/repo[/path]@ref`.
ELSEWHERE = re.compile(r"^(?P<repository>[\w.-]+/[\w.-]+)(?:/(?P<path>[^@]+))?@(?P<ref>[\w./-]+)$")


@component_cache
def _setup_actions() -> tuple[re.Pattern[str], ...]:
    """Patterns matching toolchain setup actions (`dtolnay/rust-toolchain`)."""
    from emptyproof.ecosystems import registered  # the profiles define actions with this module

    patterns: list[re.Pattern[str]] = []
    for ecosystem in registered():
        if ecosystem.ci_usage is not None:
            patterns.append(ecosystem.ci_usage)
        if (toolchain := ecosystem.toolchain) is not None:
            patterns += toolchain.versions
            if toolchain.usage is not None:
                patterns.append(toolchain.usage)
            patterns += [re.compile(re.escape(repository), re.IGNORECASE) for repository, _ in toolchain.steps]
    return tuple(patterns)


def _may_gate_unread(step: ActionStep) -> bool:
    """Whether `step` runs an action the validator does not read and may fail the pipeline: one that cannot hides no
    gate (upstream #587)."""
    return not _read_action(step) and not step.advisory


def _read_action(step: ActionStep) -> bool:
    """Whether the validator knows what `step`'s action runs: a known action not given a script that starts programs."""
    from emptyproof.ci.inert_actions import starts_programs  # the ci package reads the profiles

    return known_action(step.uses) and not starts_programs(step.uses.partition("@")[0], step.inputs)


def known_action(uses: str) -> bool:
    """Whether the validator knows what action `uses` does: local or Docker, modelled, inert
    (`policy/inert_actions.toml`), or a toolchain setup action."""
    if not ELSEWHERE.match(uses):
        return True
    from emptyproof.ci.inert_actions import inert  # the ci package reads the profiles, which import this module

    repository = uses.partition("@")[0].lower()  # pragma: no mutate (one "@": ELSEWHERE matched)
    if inert(repository):
        return True
    names = (action.name.lower() for action in known_actions())
    if any(repository == name or repository.startswith(f"{name}/") for name in names):
        return True
    return any(found.search(f"uses: {uses}") for found in _setup_actions())


def from_hook(command: Command) -> bool:
    """Whether `command` runs as a pre-commit hook (pre-commit config or `devenv.nix`), which fails if it changes a
    file."""
    return any(_defines_hook(origin) for origin in (*command.via, command.origin))


def _defines_hook(origin: Origin) -> bool:
    name = PurePosixPath(origin.path).name
    return name in PRE_COMMIT_CONFIGURATION or (name == DEVENV and bool(origin.at) and origin.at[0] in DEVENV_HOOKS)


def known_expanders() -> tuple[CommandExpander, ...]:
    """Every command expander the build systems, tools and profiles define."""
    return known(CommandExpander)


def known_actions() -> tuple[Action, ...]:
    """Every action the build systems, tools and profiles define."""
    return known(Action)


_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)


def launcher(
    name: str, prefixes: Iterable[tuple[str, ...]], with_values: frozenset[str] = frozenset(), positionals: int = 0
) -> CommandExpander:
    """An expander for launchers starting with one of `prefixes` (`("bundle", "exec")`).

    The launched command starts at the first positional argument, with the variables assigned before it. `with_values`
    are options taking a value; `positionals` counts the launcher's own positionals (`timeout 5m make`).
    """
    starts = tuple(prefixes)

    def expand(command: Command, _: Context) -> list[Expansion] | None:
        argv = resolved(command)
        prefix = starts_with(argv, *starts)
        if prefix is None or len(argv) == len(prefix):
            return None
        return _launched(argv[len(prefix) :], with_values, positionals)

    return CommandExpander(name=name, expand=expand, anywhere=True)


def _launched(words: tuple[str, ...], with_values: frozenset[str], positionals: int) -> list[Expansion]:
    rest, env = iter(words), {}
    for word in rest:
        if (assignment := _ASSIGNMENT.fullmatch(word)) is not None:
            env[assignment[1]] = assignment[2]
        elif word == "--" or not word.startswith("-"):
            if positionals and word != "--":
                positionals -= 1
                continue
            launched = (*(() if word == "--" else (word,)), *rest)
            return [Launched(argv=launched, env=env)] if launched else []
        elif word in with_values:
            next(rest, None)
    return []


def found_at(context: Context, directory: str | None, names: Iterable[str]) -> str | None:
    """The first of `names` that exists in `directory`, relative to the project root."""
    return next((path for name in names if context.project.exists(path := joined(directory, name))), None)


__all__ = [
    "CONTAINER",
    "ELSEWHERE",
    "IN_CONTAINER",
    "UNSET",
    "UNSETTLED",
    "Action",
    "CommandExpander",
    "Expansion",
    "Invocation",
    "Launched",
    "Only",
    "Script",
    "Selected",
    "UnreadableInput",
    "action_commands",
    "action_repository",
    "advised",
    "expand_command",
    "expanded",
    "fixed_runs",
    "found_at",
    "from_hook",
    "joined",
    "known_actions",
    "known_expanders",
    "launcher",
    "required",
    "runner_values",
    "script_facts",
    "variable",
]
