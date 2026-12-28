"""Testing an image (docs/rules.md, Dockerfiles): building it before merge is the core, a test that runs it
(container-structure-test, goss, a dev container's command) the rest. What they test is the Dockerfiles."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace

from project_validator.ecosystems.docker import DOCKERFILE, DOCKERFILE_ONLY, IMAGE_BUILDS, compose_build
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import has_option, option_values, starts_with
from project_validator.facts.expansion import Action
from project_validator.facts.structure import SourceFile
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import BUILT_ONLY, Definition, Run, when


def _dockerfiles(facts: Facts) -> Iterator[str]:
    """The Dockerfiles of images the project makes, not a test's own (its tests run in it)."""
    return (source.path for source in facts.of(SourceFile) if source.language == DOCKERFILE and source.role != "test")


# The Dockerfiles are what building or running the image tests.
_IMAGES = Definition(found=_dockerfiles, default=False, describe="Dockerfiles")


def _built(command: Command, _facts: Facts) -> Run | None:
    """A build of the image, but not `docker build --check`, which only lints it."""
    argv = resolved(command)
    builds = compose_build(argv) or starts_with(argv, *IMAGE_BUILDS, ("devcontainer", "build")) is not None
    if not builds or has_option(argv, "--check") or "check" in option_values(argv, "--call"):
        return None
    return replace(tested(), advisory=BUILT_ONLY)


IMAGE_BUILD = test_runner(
    name="image build",
    languages=DOCKERFILE_ONLY,
    how="docker build . (or docker/build-push-action)",
    runs=_built,
    tests=_IMAGES,
)
CONTAINER_STRUCTURE_TEST = test_runner(
    name="container-structure-test",
    languages=DOCKERFILE_ONLY,
    how="container-structure-test test --image <image> --config <tests.yaml>",
    runs=when(lambda command: starts_with(resolved(command), ("container-structure-test", "test")) is not None, tested),
    tests=_IMAGES,
)
GOSS = test_runner(
    name="goss",
    languages=DOCKERFILE_ONLY,
    how="dgoss run <image>",
    runs=when(lambda command: starts_with(resolved(command), ("dgoss", "run"), ("dcgoss", "run")) is not None, tested),
    tests=_IMAGES,
)
DEV_CONTAINER = test_runner(
    name="dev container",
    languages=DOCKERFILE_ONLY,
    how="devcontainers/ci with runCmd (or devcontainer exec)",
    runs=when(lambda command: starts_with(resolved(command), ("devcontainer", "exec")) is not None, tested),
    tests=_IMAGES,
)


def _devcontainers_ci(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`devcontainers/ci` builds the dev container, and runs its `runCmd` in it when given."""
    build = ("devcontainer", "build", "--workspace-folder", inputs.get("subFolder", "."))
    command = inputs.get("runCmd", "").strip()
    return (build, ("devcontainer", "exec", "--", *command.split())) if command else (build,)


DEVCONTAINERS_CI = Action(name="devcontainers/ci", runs=_devcontainers_ci)


__all__ = ["CONTAINER_STRUCTURE_TEST", "DEVCONTAINERS_CI", "DEV_CONTAINER", "GOSS", "IMAGE_BUILD"]
