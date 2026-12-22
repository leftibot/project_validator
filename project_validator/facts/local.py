"""Automation that runs only on developers' machines or only by hand: package.json scripts, Make targets, tox and
nox that CI never calls, git hooks (husky, lefthook, lint-staged), and pre-commit hooks neither CI nor pre-commit.ci
runs. Each becomes a local command whose advisory says why it cannot gate, expanded like CI's: what it runs is
detected but earns nothing, and the report names the tool and how to automate it. What it runs that cannot be read
hides nothing, since it cannot gate anyway. Read from files, never run."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator import policy_tables, yaml_support
from project_validator.build_systems.make import make_goals
from project_validator.core import Context
from project_validator.facts import CiJob, Command, Fact, Facts, Origin, PartlyRead, resolved
from project_validator.facts.arguments import program
from project_validator.facts.manifests import nested, read_json
from project_validator.facts.paths import directory_of
from project_validator.facts.roles import fixture_data, role
from project_validator.yaml_support import YamlError

# The job local commands run in: no CI job.
LOCAL = "(local)"


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalRun(Fact):
    """A command local automation runs (see the module): not a CI command, so only tool runs read it."""

    command: Command


_TABLE = policy_tables.load("local_automation")
_MAKEFILES = ("Makefile", "makefile", "GNUmakefile")
_TARGET = re.compile(r"^([A-Za-z][\w.-]*)\s*:(?!=)", re.MULTILINE)


def _own(path: str) -> bool:
    return role(path) not in ("vendored", "test", "template") and not fixture_data(path)


def _command(path: str, at: tuple[str, ...], argv: tuple[str, ...], why: str, directory: str | None) -> Command:
    line = " ".join(argv)
    return Command(
        origin=Origin(path=path, at=("local", *at)), job=LOCAL, argv=argv, line=line, directory=directory, advisory=why
    )


def _folder(path: str) -> str | None:
    parent = directory_of(path)
    return None if parent == "." else parent


def _scripts(context: Context, ran: list[Command]) -> Iterator[Command]:
    """package.json scripts that check code (by name) and that no CI command runs. A package.json that does not
    parse has none here: what local automation cannot read hides nothing (see the module)."""
    called = {
        (command.origin.path, str(command.origin.at[1]))
        for command in ran
        if PurePosixPath(command.origin.path).name == "package.json" and command.origin.at[:1] == ("scripts",)
    }
    names = re.compile(_TABLE["script_names"], re.IGNORECASE)
    for path in context.project.files():
        if PurePosixPath(path).name != "package.json" or not _own(path):
            continue
        scripts = nested(read_json(context.project.read_text(path)), "scripts")
        for name in scripts if isinstance(scripts, dict) else ():
            if (
                names.search(name)
                and (path, name) not in called
                and not any((path, f"{p}{name}") in called for p in ("pre", "post"))
            ):
                why = f"it runs only from the {name} script in {path}, which CI never runs"
                yield _command(path, ("scripts", name), ("npm", "run", name), why, _folder(path))


def _make(context: Context, ran: list[Command]) -> Iterator[Command]:
    """Make targets that check code (by name) and that no CI command makes."""
    called: set[tuple[str | None, str]] = set()
    for command in ran:
        if (ran_make := make_goals(command)) is not None:
            folder, goals = ran_make
            directory = None if folder == "." else folder
            called |= {(directory, goal) for goal in goals} or {(directory, "")}
    names = re.compile(_TABLE["target_names"], re.IGNORECASE)
    for path in context.project.files():
        if PurePosixPath(path).name not in _MAKEFILES or not _own(path):
            continue
        directory = _folder(path)
        targets = dict.fromkeys(_TARGET.findall(context.project.read_text(path)))
        for at, target in enumerate(targets):
            made = (directory, target) in called or (at == 0 and (directory, "") in called)
            if names.fullmatch(target) and not made:
                why = f"it runs only from make {target} ({path}), which CI never runs"
                yield _command(path, ("targets", target), ("make", target), why, directory)


def _runners(context: Context, ran: list[Command]) -> Iterator[Command]:
    """tox and nox, when a project defines them and CI runs neither."""
    programs = {program(resolved(command)) for command in ran if resolved(command)}
    for name, files in (("tox", ("tox.ini",)), ("nox", ("noxfile.py",))):
        for path in files:
            if context.project.exists(path) and name not in programs:
                why = f"it runs only from {name} ({path}), which CI never runs"
                yield _command(path, (name,), (name,), why, None)


def _pre_commit(context: Context, facts: Facts, ran: list[Command]) -> Iterator[Command]:
    """pre-commit's hooks, when neither CI nor pre-commit.ci runs them."""
    path = ".pre-commit-config.yaml"
    if not context.project.exists(path):
        return
    programs = {program(resolved(command)) for command in ran if resolved(command)}
    if programs & {"pre-commit", "prek"} or any(job.id == "pre-commit.ci" for job in facts.of(CiJob)):
        return
    why = f"it runs only from {path} on developers' machines, which neither CI nor pre-commit.ci runs"
    yield _command(path, ("hooks",), ("pre-commit", "run", "--all-files"), why, None)


def _hooks(context: Context) -> Iterator[Command]:
    """Git hooks: husky's hook scripts, lefthook's commands, lint-staged's commands."""
    hooks = frozenset(_TABLE["git_hooks"])
    for path in context.project.files(hidden=frozenset({".husky"})):
        if path.startswith(".husky/") and PurePosixPath(path).name in hooks:
            why = f"it runs only in a git hook ({path}), on developers' machines"
            yield _command(path, ("hook",), ("sh", path), why, None)
    for path, document in _lefthook(context):
        if not isinstance(document, YamlError):  # noted by `local_notes`
            for hook, body in document.items() if isinstance(document, dict) else ():
                commands = body.get("commands") if isinstance(body, dict) else None
                for name, found in commands.items() if isinstance(commands, dict) else ():
                    run = found.get("run") if isinstance(found, dict) else None
                    if isinstance(run, str) and str(hook) in hooks:
                        why = f"it runs only in a git hook ({path}: {hook}), on developers' machines"
                        yield _command(path, (str(hook), str(name)), ("sh", "-c", run), why, None)
    yield from _lint_staged(context)


def _lefthook(context: Context) -> Iterator[tuple[str, object]]:
    """Each lefthook file, with its document or why it does not parse."""
    for path in ("lefthook.yml", "lefthook.yaml", ".lefthook.yml"):
        if context.project.exists(path):
            yield path, yaml_support.loaded(context.project.read_text(path))


def local_notes(context: Context) -> list[PartlyRead]:
    """Local automation that does not parse: its commands are not read (#834)."""
    return [
        PartlyRead(origin=Origin(path=path), subject=f"the git hooks of {path}", reason=str(document))
        for path, document in _lefthook(context)
        if isinstance(document, YamlError)
    ]


def _lint_staged(context: Context) -> Iterator[Command]:
    found: object = None
    path = ""
    for candidate in (".lintstagedrc", ".lintstagedrc.json"):
        if context.project.exists(candidate):
            path, found = candidate, _json(context.project.read_text(candidate))
    if found is None and context.project.exists("package.json"):
        path, found = "package.json", (_json(context.project.read_text("package.json")) or {}).get("lint-staged")
    for glob, commands in found.items() if isinstance(found, dict) else ():
        for line in [commands] if isinstance(commands, str) else commands if isinstance(commands, list) else []:
            if isinstance(line, str):
                why = f"it runs only from lint-staged ({path}) in a git hook, on developers' machines"
                yield _command(path, ("lint-staged", str(glob)), ("sh", "-c", line), why, None)


def _json(text: str) -> dict[str, object] | None:
    found = read_json(text)
    return found if isinstance(found, dict) else None


def local_commands(context: Context, facts: Facts) -> list[Command]:
    """Each local definition CI never runs, as a command that cannot gate."""
    ran = [command for command in facts.of(Command) if command.job != LOCAL]
    return [
        *_scripts(context, ran),
        *_make(context, ran),
        *_runners(context, ran),
        *_pre_commit(context, facts, ran),
        *_hooks(context),
    ]


def local_runs(found: Iterable[Fact], facts: Facts) -> Iterator[LocalRun]:
    """The commands local automation runs, expanded, once each and only those CI does not run itself: a target that
    runs the test suite CI runs adds nothing. What could not be read hides nothing, since none of it gates."""
    seen = {(resolved(command), command.directory) for command in facts.of(Command)}
    for fact in found:
        if isinstance(fact, Command) and (key := (resolved(fact), fact.directory)) not in seen:
            seen.add(key)
            yield LocalRun(origin=fact.origin, command=fact)


__all__ = ["LOCAL", "LocalRun", "local_commands", "local_notes", "local_runs"]
