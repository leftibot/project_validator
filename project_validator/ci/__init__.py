"""Pluggable CI providers: each one knows where its configuration lives and how to turn it into jobs."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace

from project_validator import policy_tables, remote, yaml_support
from project_validator.build_configurations import BuildConfiguration, named_sanitizers
from project_validator.c_family.test_scripts import script
from project_validator.ci.inert_actions import inert
from project_validator.core import Context, Detail, Project
from project_validator.ecosystems import build_systems, registered
from project_validator.ecosystems.model import (
    ACTION_FILES,
    OWN_ACTION,
    OWN_ACTION_DEFINITION,
    VERSION_FILE_CONTENTS,
)
from project_validator.facts import (
    ActionStep,
    CiConfiguration,
    CiJob,
    Command,
    Fact,
    Facts,
    Location,
    Origin,
    StepReference,
    Unknown,
    collected,
    resolved,
)
from project_validator.facts.expansion import action_repository, required, script_facts
from project_validator.facts.jobs import Job, Toolchain
from project_validator.facts.shell import CMD, POSIX
from project_validator.facts.tools import Condition, Run, Tool, builds, known_tools, provided, runs_nothing, when
from project_validator.platforms import (
    COMPILING_ECOSYSTEMS,
    RUNNER_DEFAULT_COMPILERS,
    detect_compilers,
    detect_ecosystems,
    detect_fortran_compilers,
    detect_operating_systems,
    detect_toolchains,
    pinned_versions,
)
from project_validator.text import Pattern
from project_validator.yaml_support import scalar, turned_off

# Reads another configuration file of the project (a reusable workflow, an include), or None.
type Load = Callable[[str], object | None]
# Facts from a parsed configuration document at a path.
type FactExtractor = Callable[[str, object, Load], Iterable[Fact]]


_README = re.compile(r"README(?:\.\w+)?", re.IGNORECASE)
# Placeholder step actions, which build nothing (`placeholders.toml`).
_PLACEHOLDER_ACTIONS = frozenset(policy_tables.load("placeholders")["ci"]["actions"])
# Programs that do nothing, each as the first word of a command (policy/inert_commands.toml).
_DO_NOTHING = frozenset((name,) for name in policy_tables.load("inert_commands")["programs_that_do_nothing"])
# What a tool can do that tests (the same file).
_TESTS = frozenset(policy_tables.load("inert_commands")["capabilities_that_test"])


# The aspect of the tools that lint CI configuration; each provides it at the providers it lints.
CI_LINT = "ci-lint"


def ci_linter(name: str, provider: str, how: str, runs: Condition) -> Tool:
    """A tool that lints `provider`'s configuration, claimed by its command (`runs`), suggested as `how`."""

    def run() -> Run:
        return provided(CI_LINT, provider)

    return Tool(name=name, languages=frozenset(), can={CI_LINT: {provider: how}}, claims=when(runs, run))


@dataclass(frozen=True, slots=True, kw_only=True)
class CiProvider:
    name: str
    files: tuple[str, ...] = ()
    # The names of its files at the root, where they vary (decent_ci's `.decent_ci-<OS>.yaml`, `Jenkinsfile.<name>`).
    root_names: re.Pattern[str] | None = None
    directories: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = (".yml", ".yaml")
    # How to add a linter of its configuration (its linters are `ci_linter` tools).
    lint_hint: str = ""
    # The provider's README status badges.
    badges: tuple[Pattern, ...] = ()
    # What a configuration asks for that the provider retired, as `key: value` and why; any makes it defunct.
    retired: Callable[[object], tuple[str, ...]] | None = None
    # Why the provider's configurations run only where evidence shows it (free builds ended); else unknown
    # (`ci.defunct`).
    unproven: str = ""
    # The reusable steps (`owner/repo@ref`) a configuration uses, with their locations.
    step_references: Callable[[object], list[tuple[str, Location]]] | None = None
    facts: FactExtractor | None = None
    # The parser for `facts`: YAML, or YAML keeping repeated top-level keys (`yaml_support.load_pairs`).
    parse: Callable[[str], object] = yaml_support.load
    # Whether a file's text shows the provider is used, for files that may exist without it (pre-commit.ci's `ci:`);
    # a README badge also counts.
    recognises: Callable[[str], bool] | None = None
    # Whether the provider can be set up outside the repository, so its badge alone shows CI. Other providers' badges
    # without configuration are stale.
    configured_elsewhere: bool = False
    # Whether a `suffixes` file elsewhere is clearly the provider's configuration, for providers whose settings can
    # name any path (Azure Pipelines, upstream #486). Used only when none is at the usual paths, since beside one such
    # a file is more often shared.
    anywhere: Callable[[str], bool] | None = None

    def config_files(self, project: Project) -> list[str]:
        found = [path for path in self.files if project.exists(path)]
        if (names := self.root_names) is not None:
            found.extend(path for path in project.files() if names.fullmatch(path))
        for directory in self.directories:
            found.extend(project.files_in(directory, self.suffixes))
        if not found:
            found = self._elsewhere(project)
        recognises = self.recognises
        if recognises is None or (found and self._badged(project)):
            return found
        return [path for path in found if recognises(project.read_text(path))]

    def _elsewhere(self, project: Project) -> list[str]:
        """The files of `suffixes` anywhere in the project that are clearly the provider's (see `anywhere`)."""
        if (anywhere := self.anywhere) is None:
            return []
        return [path for path in project.files() if path.endswith(self.suffixes) and anywhere(project.read_text(path))]

    def _badged(self, project: Project) -> bool:
        """Whether a README at the root shows one of the provider's badges."""
        readmes = (path for path in project.files() if "/" not in path and _README.fullmatch(path))
        return any(badge.regex.search(project.read_text(path)) for path in readmes for badge in self.badges)


@dataclass(frozen=True, slots=True, kw_only=True)
class CiFile:
    provider: CiProvider
    path: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CiAnalysis:
    jobs: tuple[Job, ...]
    notes: tuple[str, ...]


def find_ci_files(project: Project, providers: tuple[CiProvider, ...]) -> tuple[CiFile, ...]:
    return tuple(
        CiFile(provider=provider, path=path) for provider in providers for path in provider.config_files(project)
    )


def _job_with_compilers(
    job: CiJob,
    name: str,
    os: str,
    compilers: list[str],
    configurations: set[BuildConfiguration],
    toolchains: frozenset[Toolchain],
    ecosystems: frozenset[str],
    *,
    heuristic: bool,
    compiled: bool,
    fortran: Iterable[str] = (),
) -> Job:
    # The runner's default compiler applies to compiling ecosystems, or to unrecognised ones in a compiling project.
    compiling = bool(ecosystems & COMPILING_ECOSYSTEMS) or (not ecosystems and compiled)
    default = None if compilers or not compiling else RUNNER_DEFAULT_COMPILERS.get(os)
    return Job(
        origin=job.origin,
        job=job.id,
        name=name,
        os=os,
        compilers=frozenset(compilers) if default is None else frozenset({default}),
        fortran_compilers=frozenset(fortran),
        configurations=frozenset(configurations),
        toolchains=toolchains,
        ecosystems=ecosystems,
        services=frozenset(job.services),
        default_compiler=default is not None,
        heuristic=heuristic,
    )


def _enables(value: str) -> bool:
    """Whether an action input's value is known and switches something on (`vcvarsall: false` does not)."""
    return "${{" not in value and not turned_off(value)


def _evidence(job: CiJob, facts: Iterable[Command | ActionStep]) -> str:
    """What a job shows about its tools: image, environment, commands (variables substituted), and actions with their
    known, switched-on inputs.

    Step names, conditions, unevaluated inputs, variables naming an image (the job's own image is already there), and
    commands that only print or ignore their words (`echo "Clang Format"`, #923) show nothing.
    """
    lines = [f"image: {image}" for image in (job.image,) if image]
    lines += [f"{name}: {value}" for name, value in job.env.items() if not name.upper().endswith("IMAGE")]
    for fact in facts:
        if isinstance(fact, ActionStep):
            lines.append(f"uses: {fact.uses}")
            lines += [f"{name}: {value}" for name, value in fact.inputs.items() if _enables(value)]
        elif not runs_nothing(fact):
            assignments = (f"{name}={value}" for name, value in fact.env.items() if job.env.get(name) != value)
            lines.append(" ".join((*assignments, *_compiler_evidence(resolved(fact)))))
    return "\n".join(lines)


def _compiler_evidence(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The words of a command that show its compiler, as each build system reads them."""
    for system in build_systems():
        if system.compiler_evidence is not None:
            argv = system.compiler_evidence(argv)
    return argv


def _configurations(commands: Iterable[Command], evidence: str, project: Project) -> set[BuildConfiguration]:
    """The build configurations a job's commands build, per build system (including those its build files decide),
    each with the sanitizers the commands switch on (`questions.platforms` adds those the build files' options turn
    on, read after the jobs)."""
    readers = [system.build_types for system in build_systems() if system.build_types is not None]
    configured = [found for system in build_systems() if (found := system.configured_build_types) is not None]

    def file(path: str) -> str | None:
        return project.read_text(path) if project.exists(path) else None

    commands = tuple(commands)
    types = {found for command in commands for read in readers for found in read(command)}
    types |= {found for command in commands for read_files in configured for found in read_files(command, file)}
    sanitizers = tuple(sorted(named_sanitizers((evidence,))))
    return {BuildConfiguration(build_type=build_type, sanitizers=sanitizers) for build_type in types}


def _decoded(value: str) -> object:
    """A matrix value as written; lists and mappings are held as JSON."""
    if value[:1] in ("{", "["):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _matrix_text(matrix: Mapping[str, str]) -> str:
    """A job's matrix values as JSON, objects nested rather than double-encoded (`"versions": {"ghc": "9.6"}`)."""
    return json.dumps({key: _decoded(value) for key, value in matrix.items()})


def _with_version_files(step: ActionStep, project: Project) -> ActionStep:
    """`step` with each present `*-version-file`'s contents added (as `<input>@contents`), and a `uses: ./` step with
    the repository's own action definition, for version and runtime readers (upstream #227)."""
    found = {
        f"{name}{VERSION_FILE_CONTENTS}": project.read_text(path)
        for name, path in step.inputs.items()
        if name.endswith("-version-file") and project.exists(path)
    }
    if step.uses == OWN_ACTION and (definition := next(filter(project.exists, ACTION_FILES), None)) is not None:
        found[OWN_ACTION_DEFINITION] = project.read_text(definition)
    return replace(step, inputs={**step.inputs, **found}) if found else step


def _job(
    job: CiJob,
    facts: tuple[Command | ActionStep, ...],
    project: Project,
    pinned: Mapping[str, str],
    *,
    compiled: bool,
) -> Job:
    """A job as the checks see it. A parsed job's compilers and toolchains come from its matrix, then its commands; a
    heuristic job's from the whole file."""
    commands = [fact for fact in facts if isinstance(fact, Command)]
    evidence = _evidence(job, facts)
    texts = (project.read_text(job.origin.path),) if job.heuristic else (_matrix_text(job.matrix), evidence)
    compilers = next((found for text in texts if (found := detect_compilers(text))), [])
    fortran = next((found for text in texts if (found := detect_fortran_compilers(text))), [])
    run = tuple(resolved(command) for command in commands)
    return _job_with_compilers(
        job,
        f"{job.origin.path}: {job.name}" if not job.heuristic else job.origin.path,
        job.os,
        compilers,
        _configurations(commands, evidence, project),
        detect_toolchains(
            texts, run, (_with_version_files(fact, project) for fact in facts if isinstance(fact, ActionStep)), pinned
        ),
        detect_ecosystems(texts, run),
        heuristic=job.heuristic,
        compiled=compiled,
        fortran=fortran,
    )


def job_facts(facts: Facts, project: Project) -> Iterator[Job]:
    """The CI jobs that build the project, each with what it builds and runs on, from what it runs."""
    by_job: dict[str, list[Command | ActionStep]] = {}
    for fact in facts:
        if isinstance(fact, (Command, ActionStep)):
            by_job.setdefault(fact.job, []).append(fact)
    pinned = pinned_versions(project)
    compiled = _compiles(facts)
    within = _project_families(facts)
    return (
        _within(_job(job, tuple(by_job.get(job.id, ())), project, pinned, compiled=compiled), within)
        for job in facts.of(CiJob)
        if job.builds and not _builds_nothing(job, by_job.get(job.id, ()), facts)
    )


def _builds_nothing(job: CiJob, steps: Iterable[Command | ActionStep], facts: Facts) -> bool:
    """Whether a job neither builds nor tests (docs/rules.md section 5, #773): no command it runs builds, compiles
    or tests, none could not be read, and its actions are placeholders, inert (upstream #489) or read. Other GitHub
    actions may build (CodeQL's autobuild), and so may a heuristic job, whose commands are not read. A job that only
    prints is left to the placeholder rule (upstream #480)."""
    steps = tuple(steps)
    commands = [step for step in steps if isinstance(step, Command)]
    read = {command.origin for command in commands if command.line.startswith("uses: ")}
    actions = (step for step in steps if isinstance(step, ActionStep))
    return (
        not job.heuristic
        and bool(steps)
        and not (commands and all(command.words[:1] in _DO_NOTHING for command in commands))
        and not _builds_or_tests(job, commands, facts)
        and all(step.origin in read or _runs_none(action_repository(step.uses)) for step in actions)
    )


def _builds_or_tests(job: CiJob, commands: Iterable[Command], facts: Facts) -> bool:
    """Whether a command of the job builds, compiles or tests, or what one runs is not read: an unknown it led to,
    or a project script no command is read from (`python build.py`)."""
    read_from = {fact.origin.path for fact in facts.of(Command)}
    return any(fact.job == job.id and fact.hides == "commands" for fact in facts.of(Unknown)) or any(
        builds(command) or _tests(command, facts) or script(command) not in (None, *read_from) for command in commands
    )


def _tests(command: Command, facts: Facts) -> bool:
    """Whether `command` is the run of a tool that tests (`capabilities_that_test`)."""
    return any(_TESTS & set(tool.can) and tool.claims(command, facts) is not None for tool in known_tools())


def _runs_none(repository: str) -> bool:
    return repository in _PLACEHOLDER_ACTIONS or inert(repository)


def _project_families(facts: Facts) -> frozenset[str]:
    """Family ecosystems (C, C++) the project lacks while having another of the family: cmake in a C++ project builds
    C++, not C."""
    from project_validator.facts.structure import project_languages  # structure reads the profiles

    languages = project_languages(facts)
    return frozenset(
        ecosystem.label
        for ecosystem in registered()
        if ecosystem.family is not None
        and not ecosystem.languages & languages
        and any(other.family == ecosystem.family and other.languages & languages for other in registered())
    )


def _within(job: Job, others: frozenset[str]) -> Job:
    return replace(job, ecosystems=job.ecosystems - others) if job.ecosystems & others else job


def _compiles(facts: Facts) -> bool:
    """Whether the project compiles C, C++ or Fortran (or shows no language, as a bare CI file)."""
    from project_validator.facts.structure import project_languages  # structure reads the profiles

    languages = project_languages(facts)
    compiling = {
        language
        for ecosystem in registered()
        if ecosystem.label in COMPILING_ECOSYSTEMS
        for language in ecosystem.languages
    }
    return not languages or bool(languages & compiling)


def ci_analysis(facts: Facts) -> CiAnalysis:
    """The CI jobs that build the project (see `job_facts`), and what was read only heuristically."""
    return CiAnalysis(jobs=facts.of(Job), notes=heuristic_notes(facts))


def heuristic_notes(facts: Facts) -> tuple[str, ...]:
    """What was read only heuristically, each about the file it is in: `path: why`."""
    unread = (fact for fact in facts.of(Unknown) if fact.subject == _JOBS)
    return tuple(dict.fromkeys(Detail.at(f"{fact.origin.path}: {fact.reason}", fact.origin) for fact in unread))


def strings(value: object) -> dict[str, str]:
    """A YAML mapping of scalars (an `env:` or `with:` block) as strings; empty for anything else."""
    if not isinstance(value, Mapping):
        return {}
    return {str(key): scalar(item) for key, item in value.items()}


_JOBS = "the jobs and commands"
# An unparsed configuration line; list markers and a leading `key:` are not part of its command.
_CONFIGURATION_LINE = re.compile(r"^\s*(?:-\s+)?(?:[\w.-]+:\s*)?(?P<value>.*?)\s*$")


# A key that says where a job runs (`vmImage`, `runs-on`, `pool`, ...) at line start, as `key:` or `key =`, or a
# Jenkinsfile's `agent { label '…' }` and `node('…')`.
_RUNNER_KEY = re.compile(
    r"^\s*(?:-\s*)?(?:[\w.-]*?(?:image|os|platform|agents?|labels?|machine|executor|resource_class|pool|queue|"
    r"runs-on|node|dist|instance|container|vm|macos|osx|windows|linux|freebsd)[\w.-]*\s*[:=]|agent\b|node\s*\()",
    re.IGNORECASE,
)


def _runner_lines(text: str) -> str:
    """The unparsed lines that say where jobs run (`_RUNNER_KEY`), trailing comments dropped; descriptions, comments
    and commands naming an OS do not count. A key whose value is below it (indented, a same-level sequence, or after
    an anchor) includes those lines."""
    found: list[str] = []
    under: int | None = None  # indentation of a runner key whose value is below it
    for written in text.splitlines():
        line = _TRAILING_COMMENT.sub("", written)
        indent = len(line) - len(line.lstrip())
        if under is not None and line.strip() and (indent > under or (indent == under and line.lstrip()[:2] == "- ")):
            found.append(line)
            continue
        under = None
        if (key := _RUNNER_KEY.match(line)) is not None:
            found.append(line)
            under = indent if _VALUE_BELOW.fullmatch(line[key.end() :]) else None
    return "\n".join(found)


# A key's value that is below it: empty, or only an anchor (`&image`).
_VALUE_BELOW = re.compile(r"\s*(?:&\S+\s*)?")


# A trailing comment: YAML's ` # …`, Groovy's ` // …`.
_TRAILING_COMMENT = re.compile(r"\s(?:#|//).*$")


def _heuristic_facts(ci_file: CiFile, text: str, reason: str) -> Iterator[Fact]:
    """Unparsed configuration: one job per OS it names, running each line that could be a command, in cmd for Windows
    (`.\\build.bat`), else a POSIX shell."""
    origin = Origin(path=ci_file.path)
    operating_systems = detect_operating_systems(_runner_lines(text)) or ["unknown"]
    lines = (match["value"].strip("'\"") for line in text.splitlines() if (match := _CONFIGURATION_LINE.match(line)))
    script = "\n".join(line for line in lines if line and line not in ("|", ">", "|-", ">-"))
    for os in operating_systems:
        identity = ci_file.path if len(operating_systems) == 1 else f"{ci_file.path}[{os}]"
        yield CiJob(
            origin=origin, id=identity, provider=ci_file.provider.name, name=ci_file.path, os=os, heuristic=True
        )
        dialect = CMD if os == "windows" else POSIX
        found = script_facts(script, job=identity, origin=origin, dialect=dialect)
        commands = (fact for fact in found if isinstance(fact, Command))
        yield from required(commands, _outside_trigger(ci_file.provider.name))
    yield Unknown(origin=origin, subject=_JOBS, reason=reason, hides="jobs")


def _outside_trigger(provider: str) -> str:
    """What a provider whose triggers are set outside the repository needs to run a command before merge, else ""
    (`policy/ci_setup.toml [trigger]`, docs/rules.md section 5)."""
    trigger = policy_tables.load("ci_setup")["trigger"].get(provider)
    if trigger is None or not trigger.startswith("outside"):
        return ""
    return f"the {provider} trigger set outside the repository runs it before merge"


def _file_facts(project: Project, ci_file: CiFile, *, fetch: bool = False) -> Iterator[Fact]:
    provider = ci_file.provider
    text = project.read_text(ci_file.path)
    if provider.facts is None:
        yield from _heuristic_facts(ci_file, text, f"{provider.name} is scanned heuristically")
        return
    try:
        document = provider.parse(text)
    except yaml_support.YamlError as error:
        yield from _heuristic_facts(ci_file, text, f"invalid YAML ({error}), scanned heuristically")
        return
    found = provider.facts(ci_file.path, document, _loader(project, fetch=fetch))
    yield from required(found, _outside_trigger(provider.name))
    if provider.step_references is not None:
        yield from step_references(ci_file.path, provider.step_references(document))


def step_references(path: str, references: Iterable[tuple[str, Location]]) -> Iterator[StepReference]:
    """Each reusable step the file `path` refers to, once, where it first refers to it."""
    first: dict[str, Location] = {}
    for reference, at in references:
        first.setdefault(reference, at)
    return (StepReference(origin=Origin(path=path, at=at), reference=reference) for reference, at in first.items())


# `load` key for the checkout's own `owner/repo` (from its origin remote), so self-references resolve locally.
REPOSITORY = "<repository>"
_ORIGIN = re.compile(r'\[remote "origin"\][^\[]*?\burl\s*=\s*\S*?[:/]([\w.-]+/[\w.-]+?)(?:\.git)?\s*$', re.MULTILINE)


def _repository(project: Project) -> str | None:
    if not project.exists(".git/config"):
        return None
    found = _ORIGIN.search(project.read_text(".git/config"))
    return found[1] if found else None


def _parsed(text: str | None) -> object | None:
    if text is None:
        return None
    try:
        return yaml_support.load(text)
    except yaml_support.YamlError:
        return None


def _loader(project: Project, *, fetch: bool = False) -> Load:
    def load(path: str) -> object | None:
        if path == REPOSITORY:
            return _repository(project)
        if remote.is_remote(path):
            return _parsed(remote.read(path, fetch=fetch))
        return _parsed(project.read_text(path)) if project.exists(path) else None

    return load


def ci_facts(project: Project, ci_files: tuple[CiFile, ...], *, fetch: bool = False) -> Facts:
    """The CI files, jobs, and each job's commands and reusable steps, other repositories' read from the cache (with
    `fetch`, fetched when missing; see `remote`)."""
    files = (CiConfiguration(origin=Origin(path=ci_file.path), provider=ci_file.provider.name) for ci_file in ci_files)
    from project_validator.ci.github_actions import relabelled

    read = (_file_facts(project, ci_file, fetch=fetch) for ci_file in ci_files)
    return collected((files, relabelled(project, (fact for found in read for fact in found))))


def live_ci_facts(context: Context) -> Facts:
    """`ci_facts` of the live CI files, read once a run: an expander judging a guard needs the jobs' providers."""
    project, options = context.project, context.options
    return context.shared("live CI facts", lambda: ci_facts(project, context.live_ci_files, fetch=options.fetch))
