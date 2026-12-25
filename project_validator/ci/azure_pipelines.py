"""Azure Pipelines: a pipeline read as its jobs and the commands of their steps (upstream #223).

A pipeline is `stages:` of `jobs:`, or `jobs:`, or one job of `steps:`; each `strategy: matrix:` leg is a job. The
OS comes from the pool's `vmImage` (stage or pipeline level too): Ubuntu with no pool, unknown for self-hosted
agents. `$(name)` and `${{ variables.name }}` take the pipeline's, stage's, job's and leg's variables. `script:` runs
in bash (cmd on Windows); `bash:`, `pwsh:` and `powershell:` name their shell. Known tasks run commands (`CmdLine`,
`Maven`, `MSBuild`, ...) or set up toolchains (`UseDotNet`, ...); other tasks run nothing of the project's.
`continueOnError` steps cannot fail the job.

A local template (`template: eng/build.yml`, relative to the naming file, or the root after `/`) is read in place
with its parameters and expressions evaluated (`azure_expressions`). Remote templates, unevaluable expressions and
computed matrices are unknown. Deployment jobs are not the project's jobs. With no pipeline at Azure DevOps' paths, a
YAML file elsewhere that is clearly one is read (upstream #486).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace

from project_validator import yaml_support
from project_validator.ci import CiProvider, Load, strings
from project_validator.ci.azure_expressions import Unevaluated, expand
from project_validator.ci.merge_timing import named_branches, timing
from project_validator.facts import CiJob, Fact, Origin, Unknown
from project_validator.facts.exit_status import POSIX as POSIX_SHELL
from project_validator.facts.exit_status import Shell
from project_validator.facts.expansion import advised, script_facts
from project_validator.facts.shell import CMD, POSIX, POWERSHELL, Dialect, ShellSyntaxError, command_line, split_words
from project_validator.facts.updates import AZURE_REPOSITORIES, AZURE_TASKS, Reused
from project_validator.includes import Chain, Refused, follow
from project_validator.limits import AZURE_TEMPLATES
from project_validator.platforms import detect_operating_systems
from project_validator.text import pattern
from project_validator.yaml_support import items

type _Path = tuple[str | int, ...]

_MACRO = re.compile(r"\$\((\w[\w.]*)\)|\$\{\{\s*variables\.(\w[\w.]*)\s*\}\}")
# A task's toolchain input, renamed to the GitHub setup action input the profiles read.
_TOOLCHAIN_TASKS = {
    "usedotnet": ("version", "dotnet-version"),
    "usepythonversion": ("versionSpec", "python-version"),
    "nodetool": ("versionSpec", "node-version"),
    "javatoolinstaller": ("versionSpec", "java-version"),
    "gotool": ("version", "go-version"),
}


def _variables(value: object) -> dict[str, str]:
    """Variables from a mapping or a list of `name:`/`value:` entries (`group:` and `template:` entries are unread)."""
    if isinstance(value, Mapping):
        return strings(value)
    entries = (entry for entry in items(value) if isinstance(entry, Mapping) and "name" in entry)
    return {str(entry["name"]): str(entry.get("value", "")) for entry in entries}


@dataclass(frozen=True, slots=True)
class _Reader:
    """How templates are read: the file loader, and the chain of templates to this one, pipeline first (jobs are named
    after it)."""

    load: Load
    chain: Chain

    @property
    def path(self) -> str:
        return self.chain.paths[-1]

    @property
    def pipeline(self) -> str:
        return self.chain.paths[0]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Job:
    """One leg of a job: its steps' file, its variables, and its OS."""

    reader: _Reader
    identity: str
    variables: Mapping[str, str]
    windows: bool

    @property
    def path(self) -> str:
        return self.reader.path

    def substituted(self, text: str) -> str:
        return _MACRO.sub(lambda match: self.variables.get(match[1] or match[2], match[0]), text)


def _os(pool: object, variables: Mapping[str, str]) -> str:
    if pool is None:
        return "linux"
    image = pool.get("vmImage") if isinstance(pool, Mapping) else None
    if image is None:
        return "unknown"
    named = _MACRO.sub(lambda match: variables.get(match[1] or match[2], ""), str(image))
    found = detect_operating_systems(named)
    return found[0] if found else "unknown"


def _image(container: object) -> str | None:
    image = container.get("image") if isinstance(container, Mapping) else container
    return str(image) if isinstance(image, str) else None


def _words(text: object) -> tuple[str, ...]:
    try:
        return split_words(str(text)) if isinstance(text, str) else ()
    except ShellSyntaxError:
        return ()


def _dotnet(inputs: Mapping[str, str]) -> tuple[str, ...]:
    command = inputs.get("command", "build")
    verb = inputs.get("custom", "") if command == "custom" else command
    return ("dotnet", *_words(verb), *_words(inputs.get("projects")), *_words(inputs.get("arguments")))


def _msbuild(inputs: Mapping[str, str]) -> tuple[str, ...]:
    configuration = (f"/p:Configuration={inputs['configuration']}",) if inputs.get("configuration") else ()
    return ("msbuild", *_words(inputs.get("solution")), *configuration, *_words(inputs.get("msbuildArgs")))


# Task name (no version) -> the command line it runs from its inputs.
_COMMAND_TASKS = {
    "dotnetcorecli": _dotnet,
    "maven": lambda inputs: ("mvn", *_words(inputs.get("options")), *_words(inputs.get("goals", "package"))),
    "gradle": lambda inputs: (inputs.get("gradleWrapperFile", "gradlew"), *_words(inputs.get("tasks", "build"))),
    "cmake": lambda inputs: ("cmake", *_words(inputs.get("cmakeArgs"))),
    "npm": lambda inputs: (
        ("npm", *_words(inputs.get("customCommand")))
        if inputs.get("command") == "custom"
        else ("npm", inputs.get("command", "install"))
    ),
    "msbuild": _msbuild,
    "vsbuild": _msbuild,
}
# Script tasks -> how the script is read on Windows and elsewhere.
_SCRIPT_TASKS: dict[str, tuple[Dialect, Dialect]] = {
    "cmdline": (CMD, POSIX),
    "bash": (POSIX, POSIX),
    "powershell": (POWERSHELL, POWERSHELL),
}


def _script(step: Mapping[str, object], windows: bool) -> tuple[str, str, Dialect] | None:
    """A step's script: its key, its text and how it is read."""
    for key, dialect in (
        ("script", CMD if windows else POSIX),
        ("bash", POSIX),
        ("pwsh", POWERSHELL),
        ("powershell", POWERSHELL),
    ):
        if isinstance(step.get(key), str):
            return key, str(step[key]), dialect
    return None


def _script_facts(job: _Job, step: Mapping[str, object], origin: Origin, text: str, dialect: Dialect) -> Iterator[Fact]:
    shell: Shell | None = POSIX_SHELL if dialect is POSIX else None
    directory = step.get("workingDirectory")
    facts = script_facts(
        job.substituted(text),
        job=job.identity,
        origin=origin,
        env={**job.variables, **strings(step.get("env"))},
        directory=job.substituted(directory) if isinstance(directory, str) else None,
        condition=str(step["condition"]) if isinstance(step.get("condition"), str) else None,
        dialect=dialect,
        shell=shell,
    )
    yield from advised(facts, "continueOnError" if step.get("continueOnError") is True else "")


def _task_facts(job: _Job, step: Mapping[str, object], at: _Path) -> Iterator[Fact]:
    name = str(step["task"]).partition("@")[0].lower()
    inputs = {key: job.substituted(value) for key, value in strings(step.get("inputs")).items()}
    origin = Origin(path=job.path, at=(*at, "task"))
    # A task is referenced at its version (`Bash@3`), which an updater can move.
    if "@" in str(step["task"]):
        yield Reused(origin=origin, kind=AZURE_TASKS, reference=str(step["task"]))
    if name in _SCRIPT_TASKS:
        windows_dialect, dialect = _SCRIPT_TASKS[name]
        if inputs.get("targetType", "inline") == "inline" and "script" in inputs:
            yield from _script_facts(job, step, origin, inputs["script"], windows_dialect if job.windows else dialect)
        elif "filePath" in inputs:
            program = "pwsh" if name == "powershell" else "bash"
            line = " ".join((program, inputs["filePath"], inputs.get("arguments", "")))
            yield from _script_facts(job, step, origin, line, POSIX)
    elif name in _COMMAND_TASKS:
        line = command_line(_COMMAND_TASKS[name](inputs))
        yield from _script_facts(job, step, origin, line, POSIX)


def _steps_facts(job: _Job, steps: object, at: _Path) -> Iterator[Fact]:
    for index, step in enumerate(items(steps)):
        if not isinstance(step, Mapping):
            continue
        place = (*at, index)
        if isinstance(step.get("template"), str):
            read = _template(job.reader, step, place, "commands", job.variables)
            if isinstance(read, Unknown):
                yield read
            else:
                reader, document = read
                yield from _steps_facts(replace(job, reader=reader), document.get("steps"), ("steps",))
        elif isinstance(step.get("task"), str):
            yield from _task_facts(job, step, place)
        elif (script := _script(step, job.windows)) is not None:
            key, text, dialect = script
            yield from _script_facts(job, step, Origin(path=job.path, at=(*place, key)), text, dialect)


def _toolchains(steps: object, variables: Mapping[str, str]) -> dict[str, str]:
    """The toolchain versions the job's tasks set up, renamed for the profiles, per step (a job may set up two)."""
    found: dict[str, str] = {}
    for index, step in enumerate(items(steps)):
        if isinstance(step, Mapping) and isinstance(step.get("task"), str):
            name = str(step["task"]).partition("@")[0].lower()  # pragma: no mutate (one "@", before the version)
            if name in _TOOLCHAIN_TASKS and isinstance(inputs := step.get("inputs"), Mapping):
                key, named = _TOOLCHAIN_TASKS[name]
                if key in inputs:
                    found[f"steps[{index}] {named}"] = _MACRO.sub(
                        lambda match: variables.get(match[1] or match[2], match[0]), str(inputs[key])
                    )
    return found


@dataclass(frozen=True, slots=True, kw_only=True)
class _Context:
    """Where a job is: its file (and template reader), and the variables and pool of the levels above it."""

    reader: _Reader
    variables: Mapping[str, str]
    pool: object
    prefix: str


def _legs(job: Mapping[str, object]) -> dict[str, dict[str, str]] | None:
    """A job's matrix legs by name (one unnamed leg without a matrix); None for a matrix an expression computes."""
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, Mapping) else None
    if matrix is None:
        return {"": {}}
    if not isinstance(matrix, Mapping):
        return None
    return {str(leg): strings(values) for leg, values in matrix.items()} or {"": {}}


def _job_facts(context: _Context, job: Mapping[str, object], at: _Path) -> Iterator[Fact]:
    name = str(job.get("job") or "job")
    shown = str(job.get("displayName") or name)
    legs = _legs(job)
    origin = Origin(path=context.reader.path, at=at)
    if legs is None:
        reason = "it is computed by an expression"
        yield Unknown(origin=origin, subject=f"the matrix of job {shown}", reason=reason, hides="jobs")
        return
    for leg, values in legs.items():
        variables = {**context.variables, **_variables(job.get("variables")), **values}
        os = _os(job.get("pool", context.pool), variables)
        identity = f"{context.reader.pipeline}:{context.prefix}{name}" + (f"[{leg}]" if leg else "")
        yield CiJob(
            origin=origin,
            id=identity,
            provider=AZURE_PIPELINES.name,
            name=f"{shown} ({leg})" if leg else shown,
            os=os,
            matrix={**values, **_toolchains(job.get("steps"), variables)},
            image=_image(job.get("container")),
            services=tuple(image for found in strings(job.get("services")).values() if (image := _image(found))),
            env=variables,
        )
        state = _Job(reader=context.reader, identity=identity, variables=variables, windows=os == "windows")
        yield from _steps_facts(state, job.get("steps"), (*at, "steps"))


def _template(
    reader: _Reader, entry: Mapping[str, object], at: _Path, hides: str, variables: Mapping[str, str]
) -> tuple[_Reader, Mapping[str, object]] | Unknown:
    """The template an entry names, read with its passed parameters, and the reader within it; unknown, with why, if
    not read."""
    named = str(entry["template"])
    found = _template_document(reader, named, entry.get("parameters"), variables)
    if isinstance(found, str):
        origin = Origin(path=reader.path, at=at)
        return Unknown(origin=origin, subject=f"the template {named}", reason=found, hides=hides)
    return found


def _template_document(
    reader: _Reader, named: str, passed: object, variables: Mapping[str, str]
) -> tuple[_Reader, Mapping[str, object]] | str:
    path, _, repository = named.partition("@")
    if repository not in ("", "self"):
        return "it is in another repository"
    within = path.lstrip("/") if path.startswith("/") else posixpath.join(posixpath.dirname(reader.path), path)
    reached = follow(
        reader.chain, posixpath.normpath(within), AZURE_TEMPLATES, lambda held: reader.load(held) is not None
    )
    if isinstance(reached, Refused):
        return reached.reason
    document = reader.load(reached.paths[-1])
    if not isinstance(document, Mapping):
        return "it is not a template"
    body = {key: value for key, value in document.items() if key != "parameters"}
    try:
        # Passed parameters are expanded where passed (a template's own already were).
        given = expand(passed, {"variables": variables})
        parameters = {**_defaults(document.get("parameters")), **(given if isinstance(given, Mapping) else {})}
        expanded = expand(body, {"parameters": parameters, "variables": variables})
    except Unevaluated as error:
        return str(error)
    return (replace(reader, chain=reached), expanded) if isinstance(expanded, Mapping) else "it is not a template"


def _defaults(declared: object) -> dict[str, object]:
    """A template's parameter defaults, from a list of `name:`/`default:` entries or a mapping."""
    if isinstance(declared, Mapping):
        return {str(name): default for name, default in declared.items()}
    entries = (entry for entry in items(declared) if isinstance(entry, Mapping) and "name" in entry)
    return {str(entry["name"]): entry.get("default") for entry in entries}


def _jobs_facts(context: _Context, jobs: object, at: _Path) -> Iterator[Fact]:
    for index, job in enumerate(items(jobs)):
        if not isinstance(job, Mapping):
            continue
        if isinstance(job.get("template"), str):
            yield from _templated(context, job, (*at, index), "jobs")
        elif "job" in job or "steps" in job:
            yield from _job_facts(context, job, (*at, index))


def _stages_facts(context: _Context, stages: object) -> Iterator[Fact]:
    for index, stage in enumerate(items(stages)):
        if not isinstance(stage, Mapping):
            continue
        if isinstance(stage.get("template"), str):
            yield from _templated(context, stage, ("stages", index), "stages")
            continue
        within = replace(
            context,
            variables={**context.variables, **_variables(stage.get("variables"))},
            pool=stage.get("pool", context.pool),
            prefix=f"{stage.get('stage', index)}.",
        )
        yield from _jobs_facts(within, stage.get("jobs"), ("stages", index, "jobs"))


def _templated(context: _Context, entry: Mapping[str, object], at: _Path, kind: str) -> Iterator[Fact]:
    """The jobs of the template an entry names (`jobs:`, `stages:`, or a whole pipeline for `extends`)."""
    read = _template(context.reader, entry, at, "jobs", context.variables)
    if isinstance(read, Unknown):
        yield read
        return
    reader, document = read
    within = replace(context, reader=reader)
    if kind == "jobs":
        yield from _jobs_facts(within, document.get("jobs"), ("jobs",))
    elif kind == "stages":
        yield from _stages_facts(within, document.get("stages"))
    else:
        yield from _document_facts(within, document)


def pipeline_facts(path: str, document: object, load: Load) -> Iterator[Fact]:
    """The jobs of a pipeline, one per matrix leg, with the commands each one runs."""
    if not isinstance(document, Mapping):
        return
    context = _Context(reader=_Reader(load, Chain.start(path)), variables={}, pool=None, prefix="")
    yield from _repositories(path, document)
    yield from advised(_document_facts(context, document), _timing(document))


def _trigger_branches(trigger: object) -> list[str] | None:
    """The branches a CI trigger includes (None: every branch), [] for `none`."""
    if trigger is None:
        return None
    if trigger == "none" or trigger is False:
        return []
    if isinstance(trigger, list):
        return [str(branch) for branch in trigger]
    branches = trigger.get("branches") if isinstance(trigger, Mapping) else None
    included = branches.get("include") if isinstance(branches, Mapping) else None
    return [str(branch) for branch in included] if isinstance(included, list) else None


def _timing(document: Mapping[str, object]) -> str:
    """When the pipeline runs (#806): a pull request runs it unless `pr: none`, a push to the change's branch unless
    the CI trigger names branches; after merge, a push to them, or its `schedules`."""
    branches = _trigger_branches(document.get("trigger"))
    pushed = None if branches is None else [branch.removeprefix("refs/heads/") for branch in branches]
    return timing(
        (document.get("pr") not in ("none", False), pushed is None or (bool(pushed) and not named_branches(pushed))),
        (("push", bool(pushed)), ("schedule", bool(document.get("schedules")))),
    )


def _repositories(path: str, document: Mapping[str, object]) -> Iterator[Fact]:
    """The `resources` repositories referenced at a `ref` (`refs/tags/v1.2`), whose templates are used at it."""
    resources = document.get("resources")
    repositories = resources.get("repositories") if isinstance(resources, Mapping) else None
    for index, repository in enumerate(repositories if isinstance(repositories, list) else ()):
        if (
            isinstance(repository, Mapping)
            and isinstance(name := repository.get("name"), str)
            and repository.get("ref")
        ):
            origin = Origin(path=path, at=("resources", "repositories", index))
            yield Reused(origin=origin, kind=AZURE_REPOSITORIES, reference=f"{name}@{repository['ref']}")


def _document_facts(outer: _Context, document: Mapping[str, object]) -> Iterator[Fact]:
    """A pipeline's jobs, or those of the template it extends, under its variables and pool."""
    variables = {**outer.variables, **_variables(document.get("variables"))}
    context = replace(outer, variables=variables, pool=document.get("pool", outer.pool))
    if isinstance(extends := document.get("extends"), Mapping) and "template" in extends:
        yield from _templated(context, extends, ("extends",), "extends")
    if "stages" in document:
        yield from _stages_facts(context, document["stages"])
    elif "jobs" in document:
        yield from _jobs_facts(context, document["jobs"], ("jobs",))
    elif "steps" in document:
        yield from _job_facts(context, {"job": "job", **document}, ())


# Top-level keys only a pipeline has (not a template), and those holding its work.
_PIPELINE_KEYS = ("trigger", "pr", "pool", "resources", "schedules")
_PIPELINE_KEY = re.compile(rf"^(?:{'|'.join(_PIPELINE_KEYS)}):", re.MULTILINE)
_WORK_KEYS = ("stages", "jobs", "steps")


def _clearly_a_pipeline(text: str) -> bool:
    """Whether a YAML file elsewhere is clearly a pipeline (upstream #486): a trigger, pool or resources, and a list of
    mappings under stages, jobs or steps; not a template or a GitLab file."""
    if not _PIPELINE_KEY.search(text):
        return False
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return False
    if not isinstance(document, Mapping) or not any(key in document for key in _PIPELINE_KEYS):
        return False
    work = (document[key] for key in _WORK_KEYS if key in document)
    return any(isinstance(items, list) and items and all(isinstance(item, Mapping) for item in items) for items in work)


AZURE_PIPELINES = CiProvider(
    name="Azure Pipelines",
    files=(
        *("azure-pipelines.yml", "azure-pipelines.yaml", ".azure-pipelines.yml"),
        # The Ansible collections' standard location, and Azure DevOps' old default name.
        *(".azure-pipelines/azure-pipelines.yml", ".vsts-ci.yml"),
    ),
    badges=(
        pattern(
            "Azure Pipelines",
            r"(?:dev\.azure\.com|\w+\.visualstudio\.com)/\S+/_apis/build/status|img\.shields\.io/azure-devops/build/",
        ),
    ),
    configured_elsewhere=True,
    facts=pipeline_facts,
    anywhere=_clearly_a_pipeline,
)
