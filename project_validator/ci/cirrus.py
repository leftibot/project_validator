"""Cirrus CI: `.cirrus.yml` read as its tasks and the commands of their scripts.

A task is a top-level `[<name>_]task:` (repeatable) or `[<name>_]docker_builder:` (Linux with Docker). Its name is
`name:`, else the key's prefix, else `main`. Its OS comes from its instance, else the top-level one; a
`compute_engine_instance` or docker builder uses `platform` (Linux by default), and unknown kinds
(`persistent_worker`) have an unknown OS. Each leg of `matrix:` is a task of its own, `env:` merged.

Top and task `env:` apply to scripts. `script:`/`<name>_script:` run in order: on Unix under `set -e -o pipefail`, on
Windows in cmd, which stops at a failing line. Background scripts and scripts of an `allow_failures` task cannot fail
it. Starlark configurations (`.cirrus.star`) are not read.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

from project_validator import yaml_support
from project_validator.ci import CiProvider, Load, strings
from project_validator.ci.gitlab_rules import holds
from project_validator.ci.merge_timing import NAMED, WORK, for_some_name, requirement, timing
from project_validator.facts import CiJob, Fact, Origin
from project_validator.facts.exit_status import BY_HAND, STRICT
from project_validator.facts.expansion import advised, required, script_facts
from project_validator.facts.shell import CMD, POSIX
from project_validator.text import pattern

_TASK = re.compile(r"^(?:(?P<name>\w+?)_)?(?P<kind>task|docker_builder)$")
# The instances whose OS their key says; a container's image is the job's.
_INSTANCES = {
    "container": "linux",
    "arm_container": "linux",
    "gke_container": "linux",
    "macos_instance": "macos",
    "osx_instance": "macos",
    "windows_container": "windows",
    "freebsd_instance": "freebsd",
}
_INSTANCE = re.compile(r"_(?:instance|container)$|^persistent_worker$")
_PLATFORMS = {"linux": "linux", "windows": "windows", "freebsd": "freebsd", "darwin": "macos"}
_BACKGROUND = "it runs in the background"


def _platform(instance: object) -> str:
    platform = instance.get("platform", "linux") if isinstance(instance, Mapping) else "linux"
    return _PLATFORMS.get(str(platform).lower(), "unknown")


def _where(task: Mapping[str, object], top: Mapping[str, object], docker: bool) -> tuple[str, str | None]:
    """The OS and container image of a task's instance, else the top-level one's."""
    if docker:
        return _platform(task), None
    for source in (task, top):
        for key, instance in source.items():
            if key in _INSTANCES:
                image = instance.get("image") if isinstance(instance, Mapping) and key.endswith("container") else None
                return _INSTANCES[key], None if image is None else str(image)
            if key == "compute_engine_instance":
                return _platform(instance), None
            if _INSTANCE.search(key):
                return "unknown", None
    return "unknown", None


def _legs(task: Mapping[str, object]) -> list[dict[str, object]]:
    """A task, or each leg of its matrix, `env:` merged."""
    matrix = task.get("matrix")
    base = {key: value for key, value in task.items() if key != "matrix"}
    if not isinstance(matrix, list):
        return [base]
    legs = (leg for leg in matrix if isinstance(leg, Mapping))
    return [{**base, **leg, "env": {**strings(base.get("env")), **strings(leg.get("env"))}} for leg in legs] or [base]


def _script(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(str(line) for line in value if isinstance(line, (str, int, float)))
    return None


def _task_facts(
    path: str, at: str, identity: str, task: Mapping[str, object], env: Mapping[str, str], os: str
) -> Iterator[Fact]:
    failing = "allow_failures" if task.get("allow_failures") is True else ""
    for key, value in task.items():
        if not (key == "script" or key.endswith("_script")) or (script := _script(value)) is None:
            continue
        windows = os == "windows"
        facts = script_facts(
            script,
            job=identity,
            origin=Origin(path=path, at=(at, key)),
            env=env,
            dialect=CMD if windows else POSIX,
            shell=None if windows else STRICT,
        )
        yield from advised(facts, _BACKGROUND if key.endswith("_background_script") else failing)


# The runs of a change and those after merge, as Cirrus's variables: a pull request, a push to the change's branch; a
# push to a named branch (which one is not known), a tag, a cron build.
_RUNS = {"CIRRUS_PR": "", "CIRRUS_TAG": "", "CIRRUS_CRON": "", "CIRRUS_DEFAULT_BRANCH": NAMED}
_BEFORE_MERGE = (
    {**_RUNS, "CIRRUS_PR": "1", "CIRRUS_BRANCH": "pull/1", "CIRRUS_BASE_BRANCH": NAMED},
    {**_RUNS, "CIRRUS_BRANCH": WORK},
)
_AFTER_MERGE = (
    ("push", {**_RUNS, "CIRRUS_BRANCH": NAMED}),
    ("tag", {**_RUNS, "CIRRUS_TAG": "v1", "CIRRUS_BRANCH": ""}),
    ("schedule", {**_RUNS, "CIRRUS_CRON": "nightly", "CIRRUS_BRANCH": NAMED}),
)
# Cirrus matches `=~ 'regex'` against the whole value.
_MATCHED = re.compile(r"=~\s*(['\"])(.*?)\1")


# Whether a change touches some files holds in some runs.
_CHANGES = re.compile(r"changesInclude(?:Only)?\([^)]*\)")


def _timing(task: Mapping[str, object]) -> tuple[str, str]:
    """When a task runs (#806): by hand with `trigger_type: manual`, else as its `only_if` holds in each run; and what
    it requires before merge, when that is not known."""
    if task.get("trigger_type") == "manual":
        return BY_HAND, ""
    condition = task.get("only_if")
    if not isinstance(condition, str):
        return "", ""
    text = _MATCHED.sub(lambda found: "=~ /^(?:" + found[2].replace("/", "\\/") + ")$/", condition)
    text = _CHANGES.sub("'changed'", text)  # pragma: no mutate (any word stands for it: not known)

    def runs(run: Mapping[str, str]) -> bool | None:
        return for_some_name(condition, run, lambda named: holds(text, named))

    before = [runs(run) for run in _BEFORE_MERGE]
    return timing(before, ((name, runs(run)) for name, run in _AFTER_MERGE)), requirement(before, condition)


def _pairs(document: object) -> list[tuple[str, object]]:
    found = document.items() if isinstance(document, Mapping) else document if isinstance(document, list) else ()
    return [(str(pair[0]), pair[1]) for pair in found if isinstance(pair, tuple) and len(pair) == 2]


def cirrus_facts(path: str, document: object, _load: Load) -> Iterator[Fact]:
    """Each task, one per leg of its matrix, with the commands of its scripts."""
    pairs = _pairs(document)
    top = {key: value for key, value in pairs if not _TASK.match(key)}
    seen: dict[str, int] = {}
    for key, task in pairs:
        if (kind := _TASK.match(key)) is None or not isinstance(task, Mapping):
            continue
        for leg in _legs({str(name): value for name, value in task.items()}):
            name = str(leg.get("name") or kind["name"] or "main")
            seen[name] = seen.get(name, 0) + 1
            identity = f"{path}:{name}" + (f"[{seen[name]}]" if seen[name] > 1 else "")
            os, image = _where(leg, top, kind["kind"] == "docker_builder")
            env = {**strings(top.get("env")), **strings(leg.get("env"))}
            origin = Origin(path=path, at=(key,))
            yield CiJob(origin=origin, id=identity, provider=CIRRUS_CI.name, name=name, os=os, image=image, env=env)
            when, requires = _timing(leg)
            yield from required(advised(_task_facts(path, key, identity, leg, env, os), when), requires)


CIRRUS_CI = CiProvider(
    name="Cirrus CI",
    files=(".cirrus.yml",),
    badges=(pattern("Cirrus CI", r"api\.cirrus-ci\.com/github/\S+\.svg|img\.shields\.io/cirrus/"),),
    facts=cirrus_facts,
    parse=yaml_support.load_pairs,
)
