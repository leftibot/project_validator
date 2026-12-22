"""GitLab CI: jobs are parsed, `parallel: matrix:` is expanded and the runner OS comes from the job's tags.

The pipeline is the main file over its local includes. `extends:` merges templates first (mappings deep, else
replaced); `!reference [.job, key]` is resolved. Includes from other projects, URLs or templates are not read.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Iterator, Mapping

from project_validator.ci import CiProvider, Load, ci_linter, strings
from project_validator.ci.gitlab_rules import after_merge, job_requirement
from project_validator.facts import CiJob, Command, Fact, Origin, Unknown, resolved
from project_validator.facts.arguments import program
from project_validator.facts.exit_status import STRICT, after
from project_validator.facts.expansion import advised, required, script_facts
from project_validator.facts.manifests import nested
from project_validator.facts.shell import POSIX, POWERSHELL, ShellCommand, split_script
from project_validator.facts.tools import all_of, starts, with_option
from project_validator.facts.updates import GITLAB_COMPONENTS, GITLAB_PROJECT_INCLUDES, Reused
from project_validator.includes import Chain, Refused, follow
from project_validator.limits import GITLAB_EXTENDS, GITLAB_INCLUDES, GITLAB_REFERENCES
from project_validator.platforms import detect_operating_systems
from project_validator.templates import SHELL, known
from project_validator.text import pattern
from project_validator.yaml_support import Tagged

type Variables = dict[str, str]

_RESERVED_KEYS = frozenset(
    {"stages", "variables", "default", "include", "workflow"}
    | {"image", "services", "before_script", "after_script", "cache"}
)


def _entry_combinations(entry: Mapping[str, object]) -> list[Variables]:
    values = [value if isinstance(value, list) else [value] for value in entry.values()]
    return [dict(zip(entry, map(str, combination), strict=True)) for combination in itertools.product(*values)]


def expand_parallel(parallel: object) -> list[Variables]:
    if not isinstance(parallel, Mapping) or not isinstance(matrix := parallel.get("matrix"), list):
        return [{}]
    return [
        combination for entry in matrix if isinstance(entry, Mapping) for combination in _entry_combinations(entry)
    ] or [{}]


def substitute_variables(text: str, variables: Variables) -> str:
    return SHELL.substituted(text, known(variables))


def _runner_os(tags: str) -> str:
    found = [os for os in detect_operating_systems(tags) if os != "linux"]
    return found[0] if found else "linux"


def _is_job(name: str, job: object) -> bool:
    return (
        name not in _RESERVED_KEYS
        and not name.startswith(".")
        and isinstance(job, Mapping)
        and "trigger" not in job
        and ("script" in job or "extends" in job)
    )


_SCRIPTS = ("before_script", "script", "after_script")


def _script_lines(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [line for line in value if isinstance(line, str)] if isinstance(value, list) else []


def _image(job: Mapping[str, object], defaults: Mapping[str, object]) -> object:
    image = job.get("image", defaults.get("image"))
    return image.get("name") if isinstance(image, Mapping) else image


def _services(job: Mapping[str, object], defaults: Mapping[str, object]) -> list[str]:
    """The images of a job's service containers: `services: [postgres:16]`, or entries with a `name`."""
    services = job.get("services", defaults.get("services"))
    if not isinstance(services, list):
        return []
    names = (service.get("name") if isinstance(service, Mapping) else service for service in services)
    return [name for name in names if isinstance(name, str)]


def _scripts(
    path: str, name: str, job: Mapping[str, object], defaults: Mapping[str, object]
) -> Iterator[tuple[str, str, Origin]]:
    """Each script line the job runs (its own, else the default's), with its key and location."""
    for key in _SCRIPTS:
        for number, line in enumerate(_script_lines(job.get(key, defaults.get(key)))):
            yield key, line, Origin(path=path, at=(name, key, number) if key in job else ("default", key, number))


def _substituted(lines: Iterator[tuple[str, str, Origin]], variables: Variables) -> list[tuple[str, str, Origin]]:
    return [(key, substitute_variables(line, variables), origin) for key, line, origin in lines]


def _job_facts(path: str, name: str, job: Mapping[str, object], defaults: Mapping[str, object]) -> Iterator[Fact]:
    image_name = _image(job, defaults)
    tags = json.dumps(job.get("tags", defaults.get("tags")), default=str)  # text, a date (`2024-01-01`) included
    combinations = expand_parallel(job.get("parallel"))
    # Only `allow_failure: true` is advisory; allowing some exit codes keeps the job a gate.
    advisory = "allow_failure" if job.get("allow_failure") is True else ""
    for index, variables in enumerate(combinations):
        identity = f"{path}:{name}" if len(combinations) == 1 else f"{path}:{name}[{index}]"
        env = {**strings(defaults.get("variables")), **strings(job.get("variables")), **variables}
        if (runs := job_requirement(job, env)) is False:
            continue
        timing = after_merge(job, env, defaults.get("workflow"))
        os = _runner_os(substitute_variables(tags, variables))
        yield CiJob(
            origin=Origin(path=path, at=(name,)),
            id=identity,
            provider=GITLAB_CI.name,
            name=f"{name} ({', '.join(variables.values())})" if variables else name,
            os=os,
            matrix=variables,
            image=substitute_variables(image_name, variables)
            if isinstance(image_name, str) and os == "linux"
            else None,
            services=tuple(substitute_variables(name, variables) for name in _services(job, defaults)),
            env=env,
        )
        lines = _substituted(_scripts(path, name, job, defaults), variables)
        facts = advised(_lines_facts(lines, identity, env, windows=os == "windows"), advisory or timing)
        yield from required(facts, runs if isinstance(runs, str) else "")


_AFTER_SCRIPT = "in after_script, whose failure GitLab ignores"


def _lines_facts(
    lines: list[tuple[str, str, Origin]], job: str, env: Mapping[str, str], *, windows: bool
) -> Iterator[Fact]:
    """The commands of a job's script lines.

    before_script and script run as one script (PowerShell on Windows, else a shell under `set -eo pipefail`), so a
    `set` carries over; after_script runs separately and its exit status is ignored.
    """
    script = [(text, origin) for key, text, origin in lines if key != "after_script"]
    shell = None if windows else STRICT
    for number, (text, origin) in enumerate(script):
        followed = number < len(script) - 1
        yield from script_facts(
            text,
            job=job,
            origin=origin,
            env=env,
            dialect=POWERSHELL if windows else POSIX,
            shell=shell,
            followed=followed,
        )
        if shell is not None:
            shell = after([found for found in split_script(text) if isinstance(found, ShellCommand)], shell)
    for key, text, origin in lines:
        if key == "after_script":
            facts = script_facts(text, job=job, origin=origin, env=env, dialect=POWERSHELL if windows else POSIX)
            yield from advised(facts, _AFTER_SCRIPT)


def _merged(base: Mapping[str, object], over: Mapping[str, object]) -> dict[str, object]:
    """`over` merged into `base` as GitLab does: mappings deep, other values replaced."""
    merged = dict(base)
    for key, value in over.items():
        below = merged.get(key)
        merged[key] = _merged(below, value) if isinstance(below, Mapping) and isinstance(value, Mapping) else value
    return merged


def _local_include(entry: object) -> str | None:
    """The project-relative path of a local include (`/ci/build.yml`, `{local: ...}`); None for a glob or URL."""
    path = entry.get("local") if isinstance(entry, Mapping) else entry if isinstance(entry, str) else None
    if not isinstance(path, str) or "://" in path or "*" in path:
        return None
    return path.lstrip("/")


# GitLab templates known by what they do (security scanners); their commands are not read.
_KNOWN_TEMPLATES = re.compile(
    r"(?:Security|Jobs)/(?:SAST|SAST-IaC|Secret-Detection|Dependency-Scanning|Container-Scanning)(?:\.latest)?\.gitlab-ci\.yml"
)


def _known_template(entry: object) -> str | None:
    template = entry.get("template") if isinstance(entry, Mapping) else None
    return template if isinstance(template, str) and _KNOWN_TEMPLATES.fullmatch(template) else None


def _template_facts(path: str, index: int, template: str) -> Iterator[Fact]:
    """One non-building job running a marker command (`gitlab-template Security/SAST.gitlab-ci.yml`) that the
    template's tools claim."""
    origin = Origin(path=path, at=("include", index))
    identity = f"{path}:template:{template}"
    yield CiJob(origin=origin, id=identity, provider=GITLAB_CI.name, name=template, os="linux", builds=False)
    yield Command(origin=origin, job=identity, argv=("gitlab-template", template), line=f"template: {template}")


def _reused(path: str, index: int, entry: object) -> Iterator[Fact]:
    """An include versioned by another project: a CI/CD component (`gitlab.com/org/c/build@1.2`) or a project's file at
    its `ref`."""
    if not isinstance(entry, Mapping):
        return
    origin = Origin(path=path, at=("include", index))
    if isinstance(component := entry.get("component"), str) and "@" in component:
        yield Reused(origin=origin, kind=GITLAB_COMPONENTS, reference=component)
    elif isinstance(project := entry.get("project"), str) and entry.get("ref") is not None:
        yield Reused(origin=origin, kind=GITLAB_PROJECT_INCLUDES, reference=f"{project}@{entry['ref']}")


def _include_entries(document: Mapping[str, object]) -> list[object]:
    includes = document.get("include")
    return includes if isinstance(includes, list) else [] if includes is None else [includes]


_UNREAD = Refused("it is not read")

type _Pipeline = tuple[dict[str, object], dict[str, str], list[Fact]]


def _included(path: str, document: Mapping[str, object], load: Load | None, chain: Chain | None = None) -> _Pipeline:
    """The pipeline (`document` over its local includes), the file defining each top-level key, and facts for the
    unmerged includes (known templates' jobs, else unknowns)."""
    chain = chain or Chain.start(path)
    pipeline: dict[str, object] = {}
    sources: dict[str, str] = {}
    unread: list[Fact] = []
    for index, entry in enumerate(_include_entries(document)):
        unread.extend(_reused(path, index, entry))
        if (template := _known_template(entry)) is not None:
            unread.extend(_template_facts(path, index, template))
            continue
        local = _local_include(entry)
        reached = _UNREAD if local is None else follow(chain, local, GITLAB_INCLUDES)
        found = load(reached.paths[-1]) if isinstance(reached, Chain) and load is not None else None
        if not isinstance(reached, Chain) or not isinstance(found, Mapping):
            subject = f"the include {json.dumps(entry, default=str)}"
            reason = reached.reason if isinstance(reached, Refused) else _UNREAD.reason
            origin = Origin(path=path, at=("include", index))
            unread.append(Unknown(origin=origin, subject=subject, reason=reason, hides="jobs"))
            continue
        nested, nested_sources, nested_unread = _included(reached.paths[-1], found, load, reached)
        pipeline, unread = _merged(pipeline, nested), [*unread, *nested_unread]
        sources.update(nested_sources)
    own = {str(key): value for key, value in document.items() if key != "include"}
    sources.update(dict.fromkeys(own, path))
    return _merged(pipeline, own), sources, unread


_UNDEFINED = "a template it extends is not defined"


def _extended(name: str, pipeline: Mapping[str, object], depth: int = 0) -> Mapping[str, object] | str:
    """Job `name` with its `extends` templates merged in; or why not (undefined, or nested too deep)."""
    job = pipeline.get(name)
    if not isinstance(job, Mapping):
        return _UNDEFINED
    parents = job.get("extends")
    names = parents if isinstance(parents, list) else [] if parents is None else [parents]
    merged: dict[str, object] = {}
    for parent in map(str, names):
        base = _extended(parent, pipeline, depth + 1) if GITLAB_EXTENDS.allows(depth + 1) else GITLAB_EXTENDS.reason
        if isinstance(base, str):
            return base
        merged = _merged(merged, base)
    return _merged(merged, {key: value for key, value in job.items() if key != "extends"})


def _unresolved(value: object) -> bool:
    """Whether `value` still holds a `!reference` tag (nested deeper than GitLab reads)."""
    if isinstance(value, Tagged):
        return value.tag == "!reference"
    if isinstance(value, list):
        return any(_unresolved(item) for item in value)
    return isinstance(value, Mapping) and any(_unresolved(item) for item in value.values())


def _referenced(value: object, pipeline: Mapping[str, object], depth: int = 0) -> object:
    """`value` with each `!reference [.job, key, ...]` resolved; a referenced list is spliced into a list."""
    if (
        isinstance(value, Tagged)
        and value.tag == "!reference"
        and isinstance(value.value, list)
        and GITLAB_REFERENCES.allows(depth + 1)
    ):
        return _referenced(nested(pipeline, *map(str, value.value)), pipeline, depth + 1)
    if isinstance(value, list):
        items = (_referenced(item, pipeline, depth) for item in value)
        return [part for item in items for part in (item if isinstance(item, list) else [item])]
    if isinstance(value, Mapping):
        return {key: _referenced(item, pipeline, depth) for key, item in value.items()}
    return value


def _referenced_mapping(value: Mapping[str, object], pipeline: Mapping[str, object]) -> dict[str, object]:
    return {str(key): _referenced(item, pipeline) for key, item in value.items()}


def pipeline_facts(path: str, document: object, load: Load | None = None) -> Iterator[Fact]:
    """The jobs of a pipeline, one per `parallel: matrix:` combination, with the commands each one runs."""
    if not isinstance(document, Mapping):
        return
    pipeline, sources, unread = _included(path, document, load)
    yield from unread
    default, workflow = pipeline.get("default"), pipeline.get("workflow")
    defaults = _referenced_mapping(
        {
            "image": pipeline.get("image"),
            # The pipeline's own rules: a job runs only in the pipelines they allow (#807).
            "workflow": workflow.get("rules") if isinstance(workflow, Mapping) else None,
            "variables": pipeline.get("variables"),
            **{key: pipeline[key] for key in _SCRIPTS if key in pipeline},
            **(default if isinstance(default, Mapping) else {}),
        },
        pipeline,
    )
    for name, job in pipeline.items():
        if not _is_job(name, job):
            continue
        resolved = _extended(name, pipeline)
        origin = Origin(path=(defined_in := sources[name]), at=(name,))  # every key of the pipeline is some file's
        if isinstance(resolved, str):
            yield Unknown(origin=origin, subject=f"job {name}", reason=resolved)
            continue
        referenced = _referenced_mapping(resolved, pipeline)
        if _unresolved(referenced):
            yield Unknown(origin=origin, subject=f"job {name}", reason=GITLAB_REFERENCES.reason)
        yield from _job_facts(defined_in, name, referenced, defaults)


# GitLab's CI lint API (`/api/v4/projects/<id>/ci/lint`), as a URL a command is given.
_LINT_API = re.compile(r"/api/v4/projects/\S*/ci/lint\b")


def _lint_api(command: Command) -> bool:
    """Whether `command` calls the CI lint API (`curl $CI_API/api/v4/projects/42/ci/lint`)."""
    argv = resolved(command)
    return program(argv) in {"curl", "wget", "http", "glab"} and any(_LINT_API.search(word) for word in argv[1:])


GLAB_CI_LINT = ci_linter("glab ci lint", "GitLab CI", "glab ci lint", starts(("glab", "ci", "lint")))
GITLAB_CI_LOCAL = ci_linter(
    "gitlab-ci-local --preview",
    "GitLab CI",
    "gitlab-ci-local --preview",
    all_of(starts(("gitlab-ci-local",)), with_option("--preview")),
)
LINT_API = ci_linter("the CI lint API", "GitLab CI", "the CI lint API", _lint_api)


GITLAB_CI = CiProvider(
    name="GitLab CI",
    files=(".gitlab-ci.yml",),
    lint_hint="GitLab CI: run glab ci lint (or gitlab-ci-local --preview) in CI",
    badges=(pattern("GitLab CI", r"/badges/[^\s)\]]+/pipeline\.svg|img\.shields\.io/gitlab/pipeline-status/"),),
    facts=pipeline_facts,
)
