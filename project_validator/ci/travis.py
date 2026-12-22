"""Travis CI: `.travis.yml` read as its jobs and the commands of their phases (upstream #223).

The matrix combines the root's expansion keys (`os`, `arch`, `compiler`, `env`, language versions such as `python`),
minus `jobs.exclude`. Each `jobs.include` entry (`matrix:` is the old name) adds a job, inheriting root keys and the
first value of each expansion key it does not set. `jobs.allow_failures` jobs cannot fail the build. Each phase line
runs alone; failures in `after_*` phases never fail the build. Windows jobs use Git Bash. A job with no `script` runs
its language's default, which is not read.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator, Mapping
from typing import Any

from project_validator import policy_tables
from project_validator.ci import CiProvider, Load
from project_validator.ci.merge_timing import NAMED, WORK, for_some_name, requirement, timing
from project_validator.ci.travis_conditions import holds
from project_validator.facts import CiJob, Fact, Origin, Unknown
from project_validator.facts.exit_status import POSIX as POSIX_SHELL
from project_validator.facts.expansion import advised, required, script_facts
from project_validator.facts.shell import ShellSyntaxError, split_words
from project_validator.platforms import detect_operating_systems
from project_validator.templates import SHELL, known
from project_validator.text import pattern

# Keys whose values each make a matrix job.
_LANGUAGE_VERSIONS = (
    *("python", "node_js", "go", "rvm", "ruby", "jdk", "php", "perl", "scala", "rust", "dart", "julia"),
    *("elixir", "otp_release", "ghc", "crystal", "d", "dotnet", "mono", "r", "haxe", "smalltalk", "nix"),
)
_EXPANSION = ("os", "arch", "compiler", "env", *_LANGUAGE_VERSIONS)
# Version key -> the setup action input the profiles read (`python` -> `python-version`).
_VERSION_NAMES = {
    **{key: f"{key}-version" for key in ("python", "go", "php", "perl", "scala", "julia", "elixir", "ghc", "dotnet")},
    "node_js": "node-version",
    "rvm": "ruby-version",
    "ruby": "ruby-version",
    "jdk": "java-version",
    "otp_release": "otp-version",
    "r": "r-version",
    "rust": "toolchain",
}
# A Travis JDK name (`openjdk11`); its version is the number.
_JDK_VENDOR = re.compile(r"^[a-z]+jdk(?=\d)")
_FAILING_PHASES = ("before_install", "install", "before_script", "script")
_IGNORED_PHASES = ("after_success", "after_failure", "after_script")
# Languages whose default script runs nothing a check could read.
_NO_DEFAULT_SCRIPT = frozenset({"generic", "minimal", "shell", "bash", "sh"})

type _Job = dict[str, object]


def _values(value: object) -> list[object]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _env_values(value: object) -> tuple[list[object], list[object]]:
    """The global and matrix lines of `env:` (a list is the matrix; a mapping has `global:` and `jobs:`)."""
    if isinstance(value, Mapping):
        return _values(value.get("global")), _values(value.get("jobs", value.get("matrix")))
    return [], _values(value)


def _assignments(line: object) -> dict[str, str]:
    """The variables of an env line (`A=1 B="x y"`); none for an encrypted (`secure:`) one."""
    if not isinstance(line, str):
        return {}
    try:
        words = split_words(line)
    except ShellSyntaxError:
        return {}
    return {name: value for name, sign, value in (word.partition("=") for word in words) if sign}


def _first(value: object) -> object:
    values = _values(value)
    return values[0] if values else None


def _root_jobs(root: Mapping[str, object], includes: bool) -> list[_Job]:
    """One job per combination of the root's expansion keys; one if none are set, unless only `jobs.include` builds."""
    _, env = _env_values(root.get("env"))
    keys = [key for key in _EXPANSION if (env if key == "env" else _values(root.get(key)))]
    if not keys and includes:
        return []
    choices = [env if key == "env" else _values(root[key]) for key in keys]
    return [{**root, **dict(zip(keys, combination, strict=True))} for combination in itertools.product(*choices)]


def _matches(job: Mapping[str, object], entry: object) -> bool:
    """Whether every key a `jobs.exclude` or `jobs.allow_failures` entry sets has `job`'s value."""
    return isinstance(entry, Mapping) and all(job.get(key) == value for key, value in entry.items())


def _included(root: Mapping[str, object], entry: Mapping[str, object]) -> _Job:
    firsts = {key: _first(root.get(key)) for key in _EXPANSION if key != "env" and _values(root.get(key))}
    _, env = _env_values(root.get("env"))
    if env:
        firsts["env"] = env[0]
    return {**root, **firsts, **entry}


def _jobs(root: Mapping[str, object]) -> Iterator[tuple[_Job, tuple[str | int, ...], frozenset[str]]]:
    """Each job with where it is written and its keys: the root's, then each `jobs.include` entry's."""
    section = root.get("jobs", root.get("matrix"))
    section = section if isinstance(section, Mapping) else {}
    key = "jobs" if "jobs" in root else "matrix"
    includes = [entry for entry in _values(section.get("include")) if isinstance(entry, Mapping)]
    excluded = _values(section.get("exclude"))
    own = {name: value for name, value in root.items() if name not in ("jobs", "matrix")}
    for job in _root_jobs(own, bool(includes)):
        if not any(_matches(job, entry) for entry in excluded):
            yield job, (), frozenset()
    for index, entry in enumerate(_values(section.get("include"))):
        if isinstance(entry, Mapping):
            yield _included(own, entry), (key, "include", index), frozenset(map(str, entry))


def _os(job: Mapping[str, object]) -> str:
    found = detect_operating_systems(str(job.get("os") or "linux"))
    return found[0] if found else "unknown"


def _matrix(job: Mapping[str, object]) -> dict[str, str]:
    """The job's expansion key values as its matrix, versions renamed as the profiles read them."""
    return {
        _VERSION_NAMES.get(key, key): _JDK_VENDOR.sub("", str(job[key])) if key == "jdk" else str(job[key])
        for key in _EXPANSION
        if key not in ("os", "env") and job.get(key) is not None
    }


def _name(job: Mapping[str, object], matrix: Mapping[str, str]) -> str:
    """The job's name, else its OS, matrix values and env."""
    if isinstance(job.get("name"), str):
        return str(job["name"])
    shown = [
        *([str(job["os"])] if isinstance(job.get("os"), str) else []),
        *matrix.values(),
        *([str(job["env"])] if isinstance(job.get("env"), str) else []),
    ]
    return ", ".join(shown) or "linux"


def _lines(value: object) -> list[str]:
    return [line for line in _values(value) if isinstance(line, str)]


def _environment(root: Mapping[str, object], job: _Job) -> dict[str, str]:
    """The job's variables: the global env lines, then its matrix line."""
    global_env, _ = _env_values(root.get("env"))
    own = job.get("env")
    lines = (*global_env, *([own] if not isinstance(own, (list, Mapping)) else []))
    return {name: value for line in lines for name, value in _assignments(line).items()}


def _allowed_to_fail(root: Mapping[str, object], job: _Job) -> str:
    section = root.get("jobs", root.get("matrix"))
    allowed = section.get("allow_failures") if isinstance(section, Mapping) else None
    return "allowed to fail (jobs.allow_failures)" if any(_matches(job, entry) for entry in _values(allowed)) else ""


def _phase_facts(
    path: str, job: _Job, at: tuple[str | int, ...], own: frozenset[str], identity: str, env: Mapping[str, str]
) -> Iterator[Fact]:
    """The commands of each phase line; those after the script cannot fail the job."""
    for phase in (*_FAILING_PHASES, *_IGNORED_PHASES):
        written = (*at, phase) if phase in own else (phase,)
        ignored = f"in {phase}, whose failure Travis CI ignores" if phase in _IGNORED_PHASES else ""
        for number, line in enumerate(_lines(job.get(phase))):
            origin = Origin(path=path, at=(*written, number))
            text = SHELL.substituted(line, known(env))
            yield from advised(script_facts(text, job=identity, origin=origin, env=env, shell=POSIX_SHELL), ignored)


def _job_facts(
    path: str, root: Mapping[str, object], job: _Job, at: tuple[str | int, ...], own: frozenset[str], identity: str
) -> Iterator[Fact]:
    env, matrix = _environment(root, job), _matrix(job)
    name = _name(job, matrix)
    yield CiJob(
        origin=Origin(path=path, at=at),
        id=identity,
        provider=TRAVIS_CI.name,
        name=name,
        os=_os(job),
        matrix=matrix,
        services=tuple(str(service) for service in _values(job.get("services"))),
        env=env,
    )
    language = str(job.get("language") or "")
    if "script" not in job and language and language not in _NO_DEFAULT_SCRIPT:
        reason = f"it runs the default script of language {language}, which is not read"
        yield Unknown(origin=Origin(path=path, at=at), subject=f"the commands of job {name}", reason=reason)
    timed, requires = _timing(root, job)
    when = _allowed_to_fail(root, job) or timed
    yield from required(advised(_phase_facts(path, job, at, own, identity, env), when), requires)


# The runs of a change, and those after merge (#806): `branches: only:` limits a pull request by the branch it goes
# into, so a pull request into the default branch (`NAMED`) runs before merge. A push after merge is to a named branch.
_BEFORE_MERGE = (
    {"type": "pull_request", "branch": NAMED, "tag": ""},
    {"type": "push", "branch": WORK, "tag": ""},
)
_AFTER_MERGE = (
    ("push", {"type": "push", "branch": NAMED, "tag": ""}),
    ("tag", {"type": "push", "branch": "v1", "tag": "v1"}),
    ("schedule", {"type": "cron", "branch": NAMED, "tag": ""}),
)


def _stage_condition(root: Mapping[str, object], job: _Job) -> object:
    stage = str(job.get("stage") or "").lower() or "test"
    for entry in _values(root.get("stages")):
        found = entry if isinstance(entry, Mapping) else {}
        if found.get("name") is not None and str(found["name"]).lower() == stage:
            return found.get("if")
    return None


def _timing(root: Mapping[str, object], job: _Job) -> tuple[str, str]:
    """When a job runs, by the build's, its stage's and its own `if:` conditions; and what it requires before merge,
    when that is not known."""
    conditions = [str(found) for found in (root.get("if"), _stage_condition(root, job), job.get("if")) if found]
    if not conditions:
        return "", ""

    def all_hold(run: Mapping[str, str]) -> bool | None:
        found = [holds(condition, run) for condition in conditions]
        return False if False in found else None if None in found else True

    written = " and ".join(dict.fromkeys(conditions))

    def runs(run: Mapping[str, str]) -> bool | None:
        return for_some_name(written, run, all_hold)

    before = [runs(run) for run in _BEFORE_MERGE]
    return timing(before, ((name, runs(run)) for name, run in _AFTER_MERGE)), requirement(before, written)


def travis_facts(path: str, document: object, _load: Load) -> Iterator[Fact]:
    """The jobs of `.travis.yml` with the commands each one runs."""
    if not isinstance(document, Mapping):
        return
    root = {str(key): value for key, value in document.items()}
    jobs = list(_jobs(root))
    for index, (job, at, own) in enumerate(jobs):
        identity = path if len(jobs) == 1 else f"{path}[{index}]"
        yield from _job_facts(path, root, job, at, own, identity)


def _retired_values(job: Mapping[str, object], retired: Mapping[str, Any]) -> Iterator[str]:
    """What `job` asks for that Travis CI no longer runs, as `key: value` and why (see `policy/retired_ci.toml`)."""
    if (dist := job.get("dist")) in retired["dist"]:
        yield f"dist: {dist} {retired['dist_why']}"
    if (os := job.get("os")) in retired["os"]:
        yield f"os: {os}: {retired['os_why']}"
    if job.get("osx_image") is not None:
        yield f"osx_image: {job['osx_image']}: {retired['os_why']}"


def travis_retired(document: object) -> tuple[str, ...]:
    """What `.travis.yml` jobs ask for that Travis CI has retired (upstream #488): a discontinued `dist`, or macOS."""
    if not isinstance(document, Mapping):
        return ()
    retired = policy_tables.load("retired_ci")["travis"]
    root = {str(key): value for key, value in document.items()}
    return tuple(dict.fromkeys(why for job, _, _ in _jobs(root) for why in _retired_values(job, retired)))


TRAVIS_CI = CiProvider(
    name="Travis CI",
    files=(".travis.yml",),
    badges=(pattern("Travis CI", r"travis-ci\.com/\S+\.svg|img\.shields\.io/travis/"),),
    facts=travis_facts,
    retired=travis_retired,
    unproven=policy_tables.load("retired_ci")["travis"]["unproven"],
)
