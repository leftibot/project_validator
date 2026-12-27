"""What keeps files out of an image's build context (docs/rules.md, Dockerfiles): `.dockerignore` files, and the
contexts a dev container or a Compose file builds Dockerfiles in (`devcontainer.json`'s `build.context`, a service's
`build`)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.facts import Fact, Origin
from project_validator.facts.manifests import nested, read_json, read_mapping
from project_validator.facts.paths import directory_of, joined
from project_validator.facts.settings import SettingsReader
from project_validator.facts.structure import PRODUCT_HIDDEN

DOCKERIGNORE = ".dockerignore"


@dataclass(frozen=True, slots=True, kw_only=True)
class DockerIgnore(Fact):
    """A `.dockerignore` (or BuildKit's `<Dockerfile>.dockerignore`), and whether it holds a pattern."""

    patterns: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class BuildContext(Fact):
    """A Dockerfile and the directory a build gives it as its context, both from the project's root."""

    dockerfile: str
    context: str


def _devcontainer(path: str, text: str) -> Iterator[Fact]:
    """The Dockerfile a dev container builds, in its context (by default, the Dockerfile's directory)."""
    found = read_json(text, comments=True)
    dockerfile, context = nested(found, "build", "dockerfile"), nested(found, "build", "context")
    if isinstance(dockerfile, str):
        directory = directory_of(path)
        built = joined(directory, dockerfile)
        within = joined(directory, context) if isinstance(context, str) else directory_of(built)
        yield BuildContext(origin=Origin(path=path), dockerfile=built, context=within)


# A Compose file: a default name, or one `-f` names beside it (`compose.ci.yaml`, `docker-compose.override.yml`).
_COMPOSE_FILE = re.compile(r"(?:docker-)?compose(?:\.[\w-]+)*\.ya?ml")


def _composed(path: str, text: str) -> Iterator[Fact]:
    """The Dockerfile each service of a Compose file builds, in its context: `build: ctx`, or `build.context` and
    `build.dockerfile` (relative to the context, `Dockerfile` by default). A remote context names no project file."""
    services = nested(read_mapping(text), "services")
    for service in services.values() if isinstance(services, dict) else ():
        build = nested(service, "build")
        context = build if isinstance(build, str) else nested(build, "context")
        if isinstance(build, dict) and context is None:
            context = "."
        dockerfile = nested(build, "dockerfile")
        if isinstance(context, str) and "://" not in context and not context.startswith("git@"):
            within = joined(directory_of(path), context)
            built = joined(within, dockerfile if isinstance(dockerfile, str) else "Dockerfile")
            yield BuildContext(origin=Origin(path=path), dockerfile=built, context=within)


def _read(context: Context) -> Iterator[Fact]:
    project = context.project
    for path in project.files(hidden=PRODUCT_HIDDEN):
        name = PurePosixPath(path).name
        if name.endswith(DOCKERIGNORE):
            lines = (line.strip() for line in project.read_text(path).splitlines())
            yield DockerIgnore(origin=Origin(path=path), patterns=any(line and line[0] != "#" for line in lines))
        elif name in ("devcontainer.json", ".devcontainer.json"):
            yield from _devcontainer(path, project.read_text(path))
        elif _COMPOSE_FILE.fullmatch(name):
            yield from _composed(path, project.read_text(path))


DOCKER_IGNORE_READER = SettingsReader(name="Docker build contexts", files=(), read_project=_read)


__all__ = ["DOCKERIGNORE", "DOCKER_IGNORE_READER", "BuildContext", "DockerIgnore"]
