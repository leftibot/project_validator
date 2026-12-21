"""fuzz-testing's rest (docs/rules.md section 2, #557): what keeps a corpus between runs or fuzzes continuously, and
how long each run fuzzes. The markers are in policy/fuzzing.toml."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cache
from typing import Any

from project_validator import policy_tables
from project_validator.facts import ActionStep, Command, Fact, Facts, Origin, resolved
from project_validator.facts.arguments import before_separator, program
from project_validator.facts.exit_status import BY_HAND
from project_validator.facts.fuzzing import FUZZ, FuzzingService, FuzzSeeds
from project_validator.facts.repository import RepositoryFiles
from project_validator.facts.settings import SettingsReader
from project_validator.facts.tools import known_tools, within
from project_validator.questions import runs_of

NOT_SET = "not set"


@cache
def _table() -> Mapping[str, Any]:
    return policy_tables.load("fuzzing")


@dataclass(frozen=True, slots=True, kw_only=True)
class Corpus:
    """For one unit's fuzzers: what keeps their corpus or fuzzes continuously, what outside the repository might, and
    how long each run fuzzes (`<run>: <time>`)."""

    kept: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    times: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class OtherRun:
    """A fuzzer run that is not a tool's command (a fuzzing action, a CTest fuzz test): as written, how long it
    fuzzes, and the project paths it is given."""

    name: str
    time: str
    given: tuple[str, ...] = ()


def fuzz_time(words: Iterable[str]) -> str:
    """How long a run of `words` fuzzes, by the first time option it passes; `NOT_SET` without one."""
    options: Mapping[str, str] = _table()["time"]["options"]
    found = iter(words)
    for word in found:
        name, equals, value = word.partition("=")
        if name in options:
            value = value if equals else next(found, "")
            return options[name].format(value) if value else NOT_SET
    return NOT_SET


def step_time(step: ActionStep) -> str:
    """How long a fuzzing action's step fuzzes, by its input or the documented default."""
    inputs: Mapping[str, Mapping[str, str]] = _table()["time"]["inputs"]
    for name, shown in inputs.items():
        if value := step.inputs.get(name, "").strip():
            return shown["shown"].format(value)
    defaults = [shown["shown"].format(shown["default"]) for shown in inputs.values() if "default" in shown]
    return f"{NOT_SET} ({defaults[0]} by default)" if defaults else NOT_SET


def _path(command: Command, word: str) -> str | None:
    """`word` as a path in the repository, from the command's directory; None when it can't be one."""
    directory = command.directory or "."
    if "$" in word or "$" in directory or word.startswith(("/", "~")):
        return None
    found = posixpath.normpath(posixpath.join(directory, word))
    return None if found.startswith("..") else found


def _given(tool: str, command: Command) -> tuple[str, ...]:
    """The paths `command` gives `tool` as corpus directories: plain arguments where it takes them, and
    `-seed_inputs=` lists."""
    argv = resolved(command)
    programs = _table()["arguments"].get(tool, ())
    before = before_separator(argv)
    named = program(argv)
    plain = (
        [word for word in before[1:] if not word.startswith("-")]
        if any(fnmatchcase(named, pattern) for pattern in programs)
        else []
    )
    for option in _table()["seed_options"]:
        plain.extend(
            path
            for word in argv
            if word.startswith(f"{option}=")
            for path in word.partition("=")[2].split(",")
            if path and not path.startswith("@")
        )
    return tuple(found for word in plain if (found := _path(command, word)) is not None)


def _covers(path: str, directory: str) -> bool:
    """Whether a restored `path` holds `directory` (or a directory of that name: `fuzz/corpus`)."""
    return directory == path or directory.startswith(f"{path}/") or f"/{directory}/" in f"/{path}/"


def _below(directory: str, path: str) -> str | None:
    """The directory holding `path` that matches `directory`, whose parts may be globs (`*Inputs`), anywhere."""
    wanted, parts = directory.split("/"), path.split("/")[:-1]
    for start in range(len(parts) - len(wanted) + 1):
        if all(fnmatchcase(part, glob) for part, glob in zip(parts[start:], wanted, strict=False)):
            return "/".join(parts[: start + len(wanted)])
    return None


class _Repository:
    """The committed files, the fuzz targets among them, and the steps restoring paths in each job."""

    def __init__(self, facts: Facts, targets: Iterable[str]) -> None:
        found = facts.of(RepositoryFiles)
        self.files = found[0].paths if found else frozenset()
        self.targets = frozenset(targets)
        actions = tuple(_table()["restore"]["actions"])
        self.restored: dict[str, list[tuple[str, str]]] = {}
        for step in facts.of(ActionStep):
            uses = step.uses.partition("@")[0]
            if any(uses == action or uses.startswith(f"{action}/") for action in actions):
                for line in step.inputs.get("path", "").splitlines():
                    path = posixpath.normpath(line.strip().removeprefix("./")) if line.strip() else ""
                    if path and "$" not in path and not path.startswith(("~", "/", "!")):
                        self.restored.setdefault(step.job, []).append((path, uses))

    def committed(self, directory: str, unit: str | None = None) -> str | None:
        """The directory of committed files, none a fuzz target, that is `directory`; with `unit`, the first matching
        it anywhere in the unit (a corpus the fuzzer reads itself)."""
        if unit is None:
            inside = {path: directory for path in self.files if path.startswith(f"{directory}/")}
        else:
            found = ((path, _below(directory, path)) for path in self.files if within(path, unit))
            inside = {path: below for path, below in found if below}
        if not inside or self.targets.intersection(inside):
            return None
        return min(inside.values())

    def restoring(self, job: str, directory: str) -> str | None:
        """The step of `job` restoring `directory`, if any."""
        return next((uses for path, uses in self.restored.get(job, ()) if _covers(path, directory)), None)


def _label(command: Command) -> str:
    """The run as its program and the plain arguments before its first option (`cargo fuzz run parse`)."""
    argv = resolved(command)
    plain = next((index for index, word in enumerate(argv[1:], 1) if word.startswith("-")), len(argv))
    return " ".join(argv[:plain])


def _commands(language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]) -> Iterator[tuple[str, Command]]:
    """The commands running `unit`'s fuzzers in CI, each with its fuzzer's name."""
    tools = {tool.name: tool for tool in known_tools() if FUZZ in tool.can and language in tool.languages}
    seen: set[int] = set()
    for run in runs_of(FUZZ, language, unit, facts, auxiliary=auxiliary):
        tool = tools[run.tool]  # a fuzz run is a `fuzzer` tool's, which can fuzz the run's languages
        for command in facts.of(Command):
            same = command.origin == run.origin and command.job == run.job
            if same and id(command) not in seen and tool.claims(command, facts):
                seen.add(id(command))
                yield run.tool, command


def _command_corpus(tool: str, command: Command, repository: _Repository, unit: str) -> Iterator[str]:
    """What keeps the corpus of one fuzzer run: committed or restored directories it is given or reads itself."""
    implicit = _table()["implicit"].get(tool)
    found = (*((directory, None) for directory in _given(tool, command)), *(((implicit, unit),) if implicit else ()))
    for directory, anywhere in found:
        if committed := repository.committed(directory, anywhere):
            yield f"committed seed corpus {committed}"
        elif restoring := repository.restoring(command.job, directory):
            yield f"corpus {directory} restored by {restoring}"


def _seeds(tools: Iterable[str], facts: Facts, targets: frozenset[str]) -> Iterator[str]:
    names = frozenset(tools)
    for found in facts.of(FuzzSeeds):
        if found.tool in names and found.origin.path in targets:
            yield f"seed inputs in {found.origin.path}"


def _services(facts: Facts) -> Iterator[tuple[str, str]]:
    """What fuzzes continuously, and what may outside the repository: ClusterFuzzLite's batch mode or corpus
    storage, OSS-Fuzz shown by its badge, CIFuzz without one (unknown)."""
    table = _table()
    clusterfuzzlite, oss_fuzz = table["clusterfuzzlite"], table["oss-fuzz"]
    badges = tuple(f"{found.service} ({found.origin.path} badge)" for found in facts.of(FuzzingService))
    yield from (("kept", badge) for badge in badges)
    for step in facts.of(ActionStep):
        uses, where = step.uses.partition("@")[0], step.origin.path
        if step.advisory.startswith(BY_HAND):
            continue
        if uses == clusterfuzzlite["action"]:
            mode = step.inputs.get("mode", "code-change").strip()
            if mode in clusterfuzzlite["continuous"]:
                yield "kept", f"ClusterFuzzLite {mode} fuzzing ({where})"
            elif step.inputs.get(clusterfuzzlite["storage"], "").strip():
                yield "kept", f"ClusterFuzzLite corpus storage ({where})"
        elif uses == oss_fuzz["action"] and not badges:
            yield (
                "unknown",
                f"whether OSS-Fuzz fuzzes the project, whose corpus CIFuzz reads ({where}): its badge shows it",
            )


def corpus(
    language: str,
    unit: str,
    facts: Facts,
    *,
    targets: Iterable[str],
    other: Iterable[OtherRun],
    auxiliary: tuple[str, ...] = (),
) -> Corpus:
    """What keeps `unit`'s fuzz corpus in `language`, and how long its runs fuzz; `other`: runs that are not tools
    (fuzzing actions, CTest fuzz tests), each with its time."""
    repository = _Repository(facts, targets)
    commands = tuple(_commands(language, unit, facts, auxiliary))
    services = tuple(_services(facts))
    other = tuple(other)
    kept = (
        *(found for tool, command in commands for found in _command_corpus(tool, command, repository, unit)),
        *(f"committed seed corpus {path}" for run in other for path in run.given if repository.committed(path)),
        *_seeds((tool for tool, _ in commands), facts, repository.targets),
        *(found for kind, found in services if kind == "kept"),
    )
    times = (
        *(f"{_label(command)}: {fuzz_time(resolved(command)[1:])}" for _, command in commands),
        *(f"{run.name}: {run.time}" for run in other),
    )
    return Corpus(
        kept=tuple(dict.fromkeys(kept)),
        unknowns=tuple(found for kind, found in services if kind == "unknown"),
        times=tuple(dict.fromkeys(times)),
    )


def _badges(path: str, text: str) -> Iterator[Fact]:
    """A root README's OSS-Fuzz badge."""
    if "/" not in path and re.search(_table()["oss-fuzz"]["badge"], text):
        yield FuzzingService(origin=Origin(path=path), service="OSS-Fuzz")


def _seed_reader(tool: str, files: list[str], contains: str) -> SettingsReader:
    marker = re.compile(contains)

    def read(path: str, text: str) -> Iterator[Fact]:
        if any(fnmatchcase(posixpath.basename(path), pattern) for pattern in files) and marker.search(text):
            yield FuzzSeeds(origin=Origin(path=path), tool=tool)

    return SettingsReader(name=f"{tool} seed inputs", files=tuple(files), read=read)


FUZZING_READERS = (
    SettingsReader(name="README OSS-Fuzz badge", files=("[Rr][Ee][Aa][Dd][Mm][Ee]*",), read=_badges),
    *(_seed_reader(tool, entry["files"], entry["contains"]) for tool, entry in _table()["seeds"].items()),
)

__all__ = ["FUZZING_READERS", "NOT_SET", "Corpus", "OtherRun", "corpus", "fuzz_time", "step_time"]
