"""What keeps files out of an image's build context (docs/rules.md, Dockerfiles): `.dockerignore` files, and the
contexts a dev container builds Dockerfiles in (`devcontainer.json`'s `build.context`)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.facts import Fact, Origin
from project_validator.facts.manifests import nested, read_json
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


def _read(context: Context) -> Iterator[Fact]:
    project = context.project
    for path in project.files(hidden=PRODUCT_HIDDEN):
        name = PurePosixPath(path).name
        if name.endswith(DOCKERIGNORE):
            lines = (line.strip() for line in project.read_text(path).splitlines())
            yield DockerIgnore(origin=Origin(path=path), patterns=any(line and line[0] != "#" for line in lines))
        elif name in ("devcontainer.json", ".devcontainer.json"):
            yield from _devcontainer(path, project.read_text(path))


DOCKER_IGNORE_READER = SettingsReader(name="Docker build contexts", files=(), read_project=_read)


__all__ = ["DOCKERIGNORE", "DOCKER_IGNORE_READER", "BuildContext", "DockerIgnore"]
