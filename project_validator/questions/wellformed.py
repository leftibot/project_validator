"""The wellformed question: per format and unit, which data files parse and where and why the others do not. A test
suite's data and files too large to read are reported apart."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Any

from project_validator import policy_tables
from project_validator.ci import CI_LINT
from project_validator.ci.github_actions import GITHUB_ACTIONS, action_files, local_action
from project_validator.core import Detail
from project_validator.ecosystems.docker import dockerfiles_read
from project_validator.ecosystems.javascript.analysis import tsconfig_read
from project_validator.facts import (
    NOTHING,
    ActionStep,
    CiJob,
    Command,
    ConfigurationFile,
    Facts,
    Origin,
    Unknown,
    resolved,
)
from project_validator.facts.analysis import ANALYSIS
from project_validator.facts.arguments import option_values, program
from project_validator.facts.auxiliary import selectors
from project_validator.facts.claimed import claimed, running
from project_validator.facts.structure import Unit
from project_validator.facts.tools import (
    Claim,
    InertRun,
    Run,
    Tool,
    ToolRun,
    known_tools,
    owner,
    path_words,
    tool_runs,
)
from project_validator.facts.wellformed import DataFile
from project_validator.questions import (
    FORMATS,
    Answer,
    LanguageAnswers,
    Question,
    answer_dict,
    per_unit,
    unknowns_for,
    unread,
    unread_commands,
)
from project_validator.questions.published import (
    Entry,
    commands,
    entries,
    entry_for,
    reads_file,
    run_in,
    validated,
)
from project_validator.questions.reach import selected, unknown_reach


@dataclass(frozen=True, slots=True, kw_only=True)
class WellformedAnswer:
    """Whether one format's data files in one unit parse.

    `parsed`: judged files that parse; `problems`: `path:line:column: why` for each judged file that does not;
    `test_problems`: the same for test data, which may be malformed on purpose; `unread`: path -> why it was not read.
    """

    language: str
    unit: str = "."
    parsed: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()
    test_problems: tuple[str, ...] = ()
    # Test data files that parsed; not judged.
    test_data: tuple[str, ...] = ()
    unread: Mapping[str, str]
    # The CI commands or pre-commit hooks that parse every judged file of this format (docs/rules.md section 1: a
    # parse today is a snapshot, not a gate).
    checked_by: tuple[str, ...] = ()
    # Parsed files a program CI runs must read, which refuses them when invalid: path -> program (cargo for
    # Cargo.toml; a formatter whose runs reach only some of the files, for those).
    read_by: Mapping[str, str] = NOTHING
    # Why what a formatter CI runs reaches is not known: it may check the files nothing else does.
    unknowns: tuple[str, ...] = ()

    @property
    def answer(self) -> Answer:
        return Answer.NO if self.problems else Answer.YES

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            parsed=list(self.parsed),
            problems=list(self.problems),
            test_problems=list(self.test_problems),
            test_data=list(self.test_data),
            unread=dict(self.unread),
            checked_by=list(self.checked_by),
        )


def located(file: DataFile) -> str:
    """Where and why a file does not parse, as compilers write it: `path:line:column: why`."""
    where = f":{file.line}:{file.column}" if file.line is not None and file.column is not None else ""
    return Detail(f"{file.path}{where}: {file.problem}", file=file.path, line=file.line)


def _data_files(facts: Facts, format_: str, unit: str | None, auxiliary: tuple[str, ...]) -> list[DataFile]:
    """`format_`'s files in `unit`, or in the whole project when None; of its `auxiliary` code, or else of its product
    code (see `selected`, #714)."""
    units = tuple(found.directory for found in facts.of(Unit))  # none: `owner` gives the root
    named = selectors(facts)
    return [
        file
        for file in facts.of(DataFile)
        if file.format == format_
        and (unit is None or owner(file.path, units) == unit)
        and selected(named.matching(file.path, format_), auxiliary)
    ]


def _problems(files: Iterable[DataFile]) -> tuple[str, ...]:
    return tuple(located(file) for file in files if file.problem is not None)


# Programs and pre-commit hook ids that parse each format, and those that do with a given word (`prettier --check`).
_PARSERS = {
    "JSON": (
        "check-json",
        "pretty-format-json",
        "jsonlint",
        "check-jsonschema",
        "jq",
        "ajv-cli",
        "frictionless",
        "@redocly/cli",
    ),
    "YAML": (
        "check-yaml",
        "yamllint",
        "check-jsonschema",
        "yq",
        "ansible-lint",
        "@redocly/cli",
        "container-structure-test",
    ),
    "TOML": ("check-toml", "taplo", "tombi"),
    "XML": ("check-xml", "xmllint"),
    "Dockerfile": ("hadolint",),
}
# Parsers that read their standard input when given no file (`curl … | jq .`).
_READ_INPUT = frozenset({"jq", "jsonlint", "yq"})
_WITH_WORD = {"prettier": ("--check", "-c", "--list-different"), "biome": ("check", "ci", "format", "lint")}
_PRETTIER_FORMATS = frozenset({"JSON", "YAML"})
# Formats a formatter parses with a plugin it is given (`prettier --plugin=@prettier/plugin-xml`).
_PLUGINS = {"@prettier/plugin-xml": "XML"}


def _checking_formatter(command: Command) -> str:
    """The formatter `command` runs so that it parses data files (`_WITH_WORD`) and can fail CI on them, else ""."""
    name = program(argv := resolved(command))
    checks = not command.advisory and name in _WITH_WORD and set(argv[1:]) & set(_WITH_WORD[name])
    return name if checks else ""


def _formatted(command: Command) -> frozenset[str]:
    """The formats a checking formatter `command` parses: JSON and YAML, and those of the plugins it is given."""
    given = option_values(resolved(command), "--plugin")
    return _PRETTIER_FORMATS | {_PLUGINS[found] for found in given if found in _PLUGINS}


def _formatters() -> tuple[Tool, ...]:
    """The formatters that parse data files (`_WITH_WORD`), as tools of the formats they parse."""
    languages = _PRETTIER_FORMATS | frozenset(_PLUGINS.values())
    return tuple(replace(tool, languages=languages) for tool in known_tools() if tool.name in _WITH_WORD)


# A parser's run checks the files it is given, as an analyzer's does.
_PARSES = Run(provides={ANALYSIS: frozenset({"parses"})})
# Given no file, it parses its standard input (`curl … | jq .`): no file of the project.
_READS_INPUT = replace(_PARSES, inert="it is given no file: it reads its standard input")


def _parsing(name: str) -> Claim:
    def claims(command: Command, _facts: Facts) -> Run | None:
        argv = resolved(command)
        if program(argv) != name:
            return None
        return _READS_INPUT if name in _READ_INPUT and not path_words(argv) else _PARSES

    return claims


def _parsers() -> tuple[Tool, ...]:
    """The programs and hooks that parse data files (`_PARSERS`), as tools of the formats they parse."""
    formats: dict[str, set[str]] = {}
    for format_, names in _PARSERS.items():
        for name in names:
            formats.setdefault(name, set()).add(format_)
    return tuple(Tool(name=name, languages=frozenset(found), claims=_parsing(name)) for name, found in formats.items())


def _by_origin(runs: Iterable[ToolRun | InertRun | Unknown]) -> Mapping[Origin, tuple[ToolRun | Unknown, ...]]:
    """The runs that reach some file, by the command they are."""
    found: dict[Origin, list[ToolRun | Unknown]] = {}
    for run in runs:
        if not isinstance(run, InertRun):
            found.setdefault(run.origin, []).append(run)
    return {origin: tuple(runs) for origin, runs in found.items()}


def _formatter_runs(facts: Facts) -> Mapping[Origin, tuple[ToolRun | Unknown, ...]]:
    """What each command that runs a formatter is as a run on data files: which of them it reaches is its settings'
    and arguments' to say, as for code (upstream #749). A run that reaches none is left out."""
    return _by_origin(tool_runs(facts, _formatters()))


def _parser_runs(facts: Facts) -> Mapping[Origin, tuple[ToolRun | Unknown, ...]]:
    """What each command that runs a parser is as a run on data files: the files its arguments name, or a hook's
    `files:` selects (upstream #759). A run that reaches none is left out."""
    return _by_origin(tool_runs(facts, _parsers()))


type _Runs = Mapping[str, list[ToolRun | Unknown]]


def checked_by(
    format_: str, paths: Collection[str], unit: str | None, facts: Facts
) -> tuple[dict[str, set[str]], tuple[str, ...]]:
    """The programs or hooks CI runs that parse `format_` files, each with those of `paths` (files of `unit`; None:
    of the project) its runs reach, and why what one reaches is not known."""
    names = set(_PARSERS.get(format_, ()))
    found: dict[str, set[str]] = {}
    runs: dict[str, list[ToolRun | Unknown]] = {}
    for command in facts.of(Command):
        name = program(resolved(command))
        if name in names and not command.advisory:
            made = _parser_runs
        elif _checking_formatter(command) and format_ in _formatted(command):
            made = _formatter_runs
        else:
            continue
        covering = tuple(_covering(command, unit, facts, made))
        runs.setdefault(name, []).extend(covering)
        found[name] = found.get(name, set()) | _reached(covering, paths)
    return found, _unknown(runs, set(paths).difference(*found.values()), facts)


def _covering(
    command: Command,
    unit: str | None,
    facts: Facts,
    made: Callable[[Facts], Mapping[Origin, tuple[ToolRun | Unknown, ...]]],
) -> Iterator[ToolRun | Unknown]:
    """What `command` is as a run on data files (of those `made` gives), where it counts for `unit` (None: anywhere):
    as for code, a run counts for the units it covers."""
    units = [found.directory for found in facts.of(Unit)]
    for run in facts.once(made).get(command.origin, ()):
        if unit is None or isinstance(run, Unknown) or run.covers(unit, units):
            yield run


def _reached(runs: Iterable[ToolRun | Unknown], paths: Collection[str]) -> set[str]:
    """Those of `paths` that the runs whose files are known reach."""
    known = [run for run in runs if isinstance(run, ToolRun) and not run.unread]
    return {path for path in paths if any(run.reaches(path) for run in known)}


def _unknown(runs: _Runs, left: set[str], facts: Facts) -> tuple[str, ...]:
    """Why what the formatters' `runs` reach of the files `left` unchecked is not known: a run the checkout does not
    settle, settings that could not be read, or a run of unknown files that could reach one."""
    made = [run for found in runs.values() for run in found]
    unsettled = (unread(run) for run in made if isinstance(run, Unknown))
    settings = unknowns_for((tool for tool in _formatters() if tool.name in runs), facts, hiding=("settings",))
    guessed = (
        unknown_reach(run)
        for run in made
        if isinstance(run, ToolRun) and run.unread and any(run.reaches(path) for path in left)
    )
    # A command not read may check them (docs/rules.md section 1, rule 2).
    return tuple(dict.fromkeys((*unsettled, *settings, *guessed, *unread_commands(facts))))


def _read_by(paths: Iterable[str], facts: Facts) -> dict[str, str]:
    known, ran = entries(), commands(facts)
    # A CI configuration that does not parse runs nothing, so its CI reads it on every run (ci-lint judges it).
    ci = {job.origin.path: job.provider for job in facts.of(CiJob)} | _local_actions(facts)
    found = {path: ci[path] for path in paths if path in ci}
    # A tool CI runs reads the settings files it is configured by, and the build tool its build file.
    run_tools = _settings_readers(facts)
    settings = {found.path: found.reader for found in facts.of(ConfigurationFile) if found.reader in run_tools}
    projects = _projects_read(facts, known)
    for path in paths:
        if (entry := entry_for(path, known)) is not None and (by := validated(path, entry, ran)):
            found[path] = by
        elif path in projects:
            found[path] = projects[path]
        elif path in settings:
            found[path] = settings[path]
        elif by := _build_tool(path, ran):
            found[path] = by
    return found


def _settings_readers(facts: Facts) -> set[str]:
    """The tools CI runs that read their settings files: those that can fail CI, a formatter run on data files alone
    (no run on code), and a CI linter (zizmor's `.github/zizmor.yml`, upstream #944)."""
    found = {run.tool for run in facts.of(ToolRun) if not run.advisory}
    found |= {name for command in facts.of(Command) if (name := _checking_formatter(command))}
    return found | set(running(claimed(facts, CI_LINT)))


def _projects_read(facts: Facts, known: Iterable[Entry]) -> dict[str, str]:
    """The project file each tsc run reads, whatever its name (`tsc -p tsconfig.worker.json`, upstream #946), with the
    program that reads it: those that validate a `tsconfig.json` (policy/published_schemas.toml)."""
    entry = entry_for("tsconfig.json", known)
    # The table always names tsconfig.json.
    programs = {found[0] for found in entry.programs} if entry is not None else set()  # pragma: no mutate
    return {
        tsconfig_read(command): name
        for command in facts.of(Command)
        if (name := program(resolved(command))) in programs
    }


def _local_actions(facts: Facts) -> dict[str, str]:
    """The metadata of each local action, which GitHub Actions reads each time a step that can fail a change uses it
    (#708)."""
    return {
        path: GITHUB_ACTIONS.name
        for step in facts.of(ActionStep)
        if not step.advisory and (directory := local_action(step.uses)) is not None
        for path in action_files(directory)
    }


_BUILD_READERS = policy_tables.load("build_file_readers")["file"]


def _build_tool(path: str, ran: Iterable[Command]) -> str:
    """The build tool CI runs that reads build file `path` (policy/build_file_readers.toml), or ""."""
    for entry in _BUILD_READERS:
        for command in ran:
            argv, directory = resolved(command), run_in(command)
            runs = any(program(argv) == found[0] and set(found[1:]) <= set(argv[1:]) for found in entry["programs"])
            if runs and _reads(entry, argv, directory, path):
                return program(argv)
    return ""


def _reads(entry: Mapping[str, Any], argv: tuple[str, ...], directory: str, path: str) -> bool:
    """Whether a build tool of `entry` run in `directory` reads build file `path` (see `reads_file`); with `reads =
    "dockerfile"`, the Dockerfile an image build reads (see `dockerfiles_read`)."""
    reads = entry["reads"]
    if reads == "dockerfile":
        return path in dockerfiles_read(argv, directory)
    return PurePosixPath(path).name in entry["names"] and reads_file(argv, directory, path, reads)


def _relabelled(files: list[DataFile], read_by: Mapping[str, str]) -> list[DataFile]:
    """The files, those a tool CI runs reads made product code."""
    # A file a tool CI runs reads is no test data, wherever it is (fuzz/Cargo.toml).
    return [replace(file, role="product") if file.path in read_by and file.role == "test" else file for file in files]


def _test_data(files: Iterable[DataFile]) -> tuple[str, ...]:
    """The paths of the test data files that were read."""
    return tuple(file.path for file in files if file.role == "test" and file.unread is None)


def _checks(
    format_: str, judged: Collection[str], parsed: Collection[str], unit: str | None, facts: Facts
) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...]]:
    """What checks the `judged` files (see `checked_by`): what checks every one of them, which checks the format
    here; for what checks only some, those of the `parsed` files it reads; and why a formatter's reach is not known."""
    checks, unknowns = checked_by(format_, judged, unit, facts)
    whole = tuple(name for name, reached in checks.items() if len(reached) == len(judged))
    some = {path: name for name, reached in checks.items() if name not in whole for path in reached if path in parsed}
    return whole, some, unknowns


def wellformed_answer(
    format_: str, facts: Facts, unit: str | None = None, auxiliary: tuple[str, ...] = ()
) -> WellformedAnswer:
    """How the files of `format_` in `unit` (the whole project when None) parse: its `auxiliary` code's, or else its
    product code's."""
    files = _data_files(facts, format_, unit, auxiliary)
    read_by = _read_by([file.path for file in files if file.unread is None and file.problem is None], facts)
    files = _relabelled(files, read_by)
    judged = [file for file in files if file.role != "test" and file.unread is None]
    parsed = tuple(file.path for file in judged if file.problem is None)
    whole, some, unknowns = _checks(format_, [file.path for file in judged], parsed, unit, facts)
    return WellformedAnswer(
        language=format_,
        unit=unit or ".",
        read_by={**some, **read_by},
        parsed=parsed,
        problems=_problems(judged),
        test_problems=_problems(file for file in files if file.role == "test"),
        test_data=_test_data(files),
        unread={file.path: file.unread for file in files if file.unread is not None},
        checked_by=whole,
        unknowns=unknowns,
    )


def wellformed_files(language: str, facts: Facts) -> LanguageAnswers[WellformedAnswer]:
    """One answer per format in each unit holding its files (docs/rules.md section 1: every check per unit)."""
    # Its answer holds test data's own findings (`test_problems`): tests are no place apart.
    return per_unit(
        language,
        facts,
        lambda unit, named: wellformed_answer(language, facts, unit, named),
        apart=True,
        tests=False,  # pragma: no mutate (None reads as False)
    )


WELLFORMED_QUESTION = Question(
    name="wellformed",
    description="Which data files of each format in each unit parse, and where do the others break?",
    answer=wellformed_files,
    kinds=FORMATS,
)

__all__ = ["WELLFORMED_QUESTION", "WellformedAnswer", "located", "wellformed_answer", "wellformed_files"]
