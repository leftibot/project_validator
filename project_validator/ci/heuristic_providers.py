"""CI providers detected by their configuration files and scanned heuristically."""

from __future__ import annotations

import re
from collections.abc import Iterator

from project_validator.ci import CiProvider, Load
from project_validator.facts import CiJob, Fact, Origin
from project_validator.facts.exit_status import ERREXIT
from project_validator.facts.expansion import script_facts
from project_validator.text import pattern

# A project may keep one pipeline per branch or task, each named after `.`, `_` or `-` (upstream #764).
JENKINS = CiProvider(
    name="Jenkins",
    files=("Jenkinsfile",),
    root_names=re.compile(r"Jenkinsfile[._-][\w.-]+"),
    badges=(pattern("Jenkins", r"/buildStatus/icon\b|/job/\S+/badge/icon\b|img\.shields\.io/jenkins/build"),),
    configured_elsewhere=True,
)
BUILDKITE = CiProvider(
    name="Buildkite",
    files=(".buildkite/pipeline.yml", "buildkite.yml"),
    badges=(pattern("Buildkite", r"badge\.buildkite\.com/"),),
    configured_elsewhere=True,
)
DRONE = CiProvider(
    name="Drone",
    files=(".drone.yml",),
    badges=(pattern("Drone", r"/api/badges/[^/\s]+/[^/\s]+/status\.svg|img\.shields\.io/drone/build/"),),
)
BITBUCKET_PIPELINES = CiProvider(name="Bitbucket Pipelines", files=("bitbucket-pipelines.yml",))
WOODPECKER = CiProvider(
    name="Woodpecker",
    files=(".woodpecker.yml",),
    directories=(".woodpecker",),
    badges=(pattern("Woodpecker", r"/api/badges/\d+/status\.svg"),),
)
# OCaml-CI tests every opam package of a GitHub repository that installs its app; it has no configuration file.
OCAML_CI = CiProvider(
    name="OCaml-CI",
    badges=(pattern("OCaml-CI", r"ocaml\.ci\.dev/badge/|ci\.ocamllabs\.io/badge/"),),
    configured_elsewhere=True,
)
# Kokoro, Google's CI: a job's `.cfg` names the script it runs (`build_file: "<repository>/path/to/script.sh"`, the
# checkout being under its repository's name); jobs and triggers live on Google's side.
_KOKORO_JOB = re.compile(r"^build_file:", re.MULTILINE)
_BUILD_FILE = re.compile(r'^build_file:\s*"(?P<path>[^"]+)"', re.MULTILINE)


def kokoro_facts(path: str, document: object, _load: Load) -> Iterator[Fact]:
    """The job of a Kokoro `.cfg`: the script its `build_file` names, run from the project's root."""
    if not isinstance(document, str) or (found := _BUILD_FILE.search(document)) is None:
        return
    script = found["path"].partition("/")[2]
    if not script:
        return
    origin = Origin(path=path, at=("build_file",))
    yield CiJob(origin=Origin(path=path), id=path, provider=KOKORO.name, name=path, os="linux", image="", env={})
    yield from script_facts(f"./{script}", job=path, origin=origin, env={}, directory=".", shell=ERREXIT)


KOKORO = CiProvider(
    name="Kokoro",
    directories=("kokoro", ".kokoro"),
    suffixes=(".cfg",),
    configured_elsewhere=True,
    anywhere=lambda text: _KOKORO_JOB.search(text) is not None,
    facts=kokoro_facts,
    parse=str,
)
