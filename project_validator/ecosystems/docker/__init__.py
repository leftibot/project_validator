"""Docker: Dockerfiles, judged as a format for hygiene.

A Dockerfile must parse (`dockerfile.py`), be linted by hadolint (also its security rules, beside checkov, trivy and
KICS), and have its image scanned for vulnerable packages in CI (`tools.py`). Compose files are YAML (the Data format).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.arguments import option_values, positional, program, starts_with
from project_validator.facts.paths import joined

if TYPE_CHECKING:  # ignore.py reads the project's structure, which imports the ecosystems
    from project_validator.ecosystems.docker.ignore import BuildContext

DOCKERFILE = "Dockerfile"
DOCKERFILE_ONLY = frozenset({DOCKERFILE})
# The files `docker compose` reads by default, in a folder.
COMPOSE_FILES = tuple(
    f"{name}{override}.{suffix}"
    for name in ("compose", "docker-compose")
    for override in ("", ".override")
    for suffix in ("yaml", "yml")
)
# Options of `docker` and `docker compose` before the subcommand that take a value.
_COMPOSE_VALUES = frozenset(
    {
        *("-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory", "--ansi"),
        *("--progress", "--parallel", "--context", "-c", "-H", "--host", "--config", "-l", "--log-level"),
    }
)
# Commands that build an image from a Dockerfile and a context.
IMAGE_BUILDS = (
    ("docker", "build"),
    ("docker", "buildx", "build"),
    ("docker", "image", "build"),
    ("podman", "build"),
    ("buildah", "build"),
    ("buildah", "bud"),
)


# Options of an image build that take a separate value; its one positional argument is the build context.
_BUILD_VALUES = frozenset(
    {
        *("-t", "--tag", "-f", "--file", "--build-arg", "--build-context", "--target", "--platform", "--label"),
        *("--cache-from", "--cache-to", "--secret", "--ssh", "--network", "--progress", "-o", "--output"),
        *("--iidfile", "--metadata-file", "--builder", "--add-host", "--shm-size", "--ulimit", "-m", "--memory"),
        *("--annotation", "--attest", "--allow", "--call", "--provenance", "--sbom"),
    }
)


def dockerfiles_read(argv: tuple[str, ...], directory: str, composed: Iterable[BuildContext] = ()) -> tuple[str, ...]:
    """The Dockerfiles an image build run in `directory` may read, from the project's root: its `-f`/`--file`, else
    its context's `Dockerfile` (or `Containerfile`). Each positional word may be the context: the value of an option
    not known to take one is too. Standard input (`-`) or a remote context names no project file. A Compose build
    reads those its Compose files' services build, of `composed`."""
    if compose_build(argv):
        # `-f` names files from where it runs; the default names are looked up in --project-directory.
        named = [joined(directory, name) for name in option_values(argv, "-f", "--file")]
        folder = joined(directory, next(iter(option_values(argv, "--project-directory")), "."))
        files = set(named or (joined(folder, name) for name in COMPOSE_FILES))
        return tuple(dict.fromkeys(built.dockerfile for built in composed if built.origin.path in files))
    prefix = starts_with(argv, *IMAGE_BUILDS)
    if prefix is None:
        return ()
    # From the last word of the prefix, which `positional` skips as it would a program.
    words, options = positional(argv[len(prefix) - 1 :], _BUILD_VALUES)
    if given := options.get("-f") or options.get("--file"):
        return (_from_root(directory, given),)
    return tuple(
        _from_root(directory, posixpath.join(word, name)) for word in words for name in ("Dockerfile", "Containerfile")
    )


def compose_build(argv: tuple[str, ...]) -> bool:
    """`docker compose build` or `docker-compose build`, global options (`-f compose.ci.yaml`) between; not a
    `build` a service's command names (`docker compose run app make build`)."""
    words, name = positional(argv, _COMPOSE_VALUES)[0], program(argv)
    return (
        words[:1] == ["build"] if name == "docker-compose" else name == "docker" and words[:2] == ["compose", "build"]
    )


def _from_root(directory: str, path: str) -> str:
    return posixpath.normpath(posixpath.join(directory, path))


DOCKER = Ecosystem(
    label="Docker",
    links={"Dockerfile": "https://docs.docker.com/reference/dockerfile/"},
    kind="format",
    languages=DOCKERFILE_ONLY,
    source_suffixes={".Dockerfile": DOCKERFILE, ".dockerfile": DOCKERFILE},
    source_names={"Dockerfile": DOCKERFILE, "Containerfile": DOCKERFILE, "Dockerfile.*": DOCKERFILE},
    not_source_names=("*.dockerignore",),
    ci_programs=(
        *IMAGE_BUILDS,
        ("docker", "compose"),
        ("docker-compose",),
        ("hadolint",),
        ("trivy", "image"),
    ),
    # Actions that build an image or set up its builder.
    ci_usage=re.compile(r"(?<![\w-])(?:build-push-action|setup-buildx-action|setup-docker-action|bake-action)\b"),
)
