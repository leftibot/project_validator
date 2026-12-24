"""Dockerfile tools: hadolint, misconfiguration scanners, image auditors, and versioned base images as `Reused`."""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterator, Mapping

from project_validator.core import Context
from project_validator.ecosystems.docker import DOCKERFILE_ONLY, IMAGE_BUILDS
from project_validator.ecosystems.docker.dockerfile import Instruction, instructions
from project_validator.ecosystems.docker.files import dockerfiles
from project_validator.facts import Command, Fact, Facts, Origin, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import has_option, option_values, program, starts_with
from project_validator.facts.audit import audited, auditor
from project_validator.facts.expansion import Action
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader
from project_validator.facts.tools import ABOVE_THRESHOLD, Run, combined, defined_by, starts, when
from project_validator.facts.updates import DOCKERFILE_IMAGES, BaseImage, Reused, versioned_image
from project_validator.tools.misconfiguration import misconfiguration_scanners

# --- hadolint -------------------------------------------------------------------------------------------------------


def _hadolint_configuration(command: Command) -> list[str]:
    argv = resolved(command)
    return option_values(argv, "--config", "-c") if program(argv) == "hadolint" else []


HADOLINT_SETTINGS = SettingsReader(
    name="hadolint", files=(".hadolint.yaml", ".hadolint.yml"), named_by=_hadolint_configuration
)
# hadolint's `--failure-threshold`: it fails on findings of this severity and above (`info` by default, `style` below
# it). `warning` and `error` let findings through; `none` and `ignore` never fail.
_EVERY_FINDING = frozenset({"style", "info"})
_NEVER = frozenset({"none", "ignore"})


def _hadolint(command: Command, _facts: Facts, found: Callable[..., Run]) -> Run | None:
    """A hadolint run, weaker when its failure threshold lets findings through."""
    argv = resolved(command)
    if starts_with(argv, ("hadolint",)) is None:
        return None
    given = option_values(argv, "--failure-threshold", "-t")
    threshold = given[-1].lower() if given else "info"
    if threshold in _NEVER:
        return found(advisory=f"it never fails: --failure-threshold {threshold}")
    return found(advisory="" if threshold in _EVERY_FINDING else ABOVE_THRESHOLD)


# hadolint's rules include security ones (non-root USER, pinned versions), so it is also a scanner.
HADOLINT = combined(
    analyzer(
        name="hadolint",
        languages=DOCKERFILE_ONLY,
        how="hadolint Dockerfile (or hadolint/hadolint-action)",
        analyses=lambda command, facts: _hadolint(command, facts, analysed),
        rules=defined_by(files=(HADOLINT_SETTINGS.name,)),
    ),
    scanner(
        name="hadolint",
        languages=DOCKERFILE_ONLY,
        how="hadolint Dockerfile (its security rules: a non-root USER, pinned versions)",
        scans=lambda command, facts: _hadolint(command, facts, scanned),
    ),
)
# Docker's build checks: `docker build --check` (`--call=check`) lints the Dockerfile without building it, and exits
# non-zero on any finding.


def _checks(command: Command) -> bool:
    argv = resolved(command)
    return starts_with(argv, *IMAGE_BUILDS[:3]) is not None and (
        has_option(argv, "--check") or "check" in option_values(argv, "--call")
    )


DOCKER_BUILD_CHECKS = analyzer(
    name="Docker build checks",
    languages=DOCKERFILE_ONLY,
    how="docker build --check .",
    analyses=when(_checks, analysed),
)


def _hadolint_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`hadolint/hadolint-action` lints its `dockerfile` input (Dockerfile by default) with its `config`, failing on
    its `failure-threshold` (unless `no-fail`)."""
    configuration = ("--config", inputs["config"]) if inputs.get("config") else ()
    threshold = ("--failure-threshold", inputs["failure-threshold"]) if inputs.get("failure-threshold") else ()
    never = ("--no-fail",) if inputs.get("no-fail") == "true" else ()
    return (("hadolint", *configuration, *threshold, *never, inputs.get("dockerfile", "Dockerfile")),)


HADOLINT_ACTION = Action(name="hadolint/hadolint-action", runs=_hadolint_action)

MISCONFIGURATION_SCANNERS = misconfiguration_scanners(DOCKERFILE_ONLY)


# --- the image's packages -------------------------------------------------------------------------------------------

TRIVY_IMAGE = auditor(
    name="trivy",
    languages=DOCKERFILE_ONLY,
    how="trivy image <image> (or aquasecurity/trivy-action, which scans an image unless told otherwise)",
    audits=when(starts(("trivy", "image"), ("trivy", "i")), audited),
)
GRYPE = auditor(
    name="grype",
    languages=DOCKERFILE_ONLY,
    how="grype <image> (or anchore/scan-action)",
    audits=when(starts(("grype",)), audited),
)
DOCKER_SCOUT = auditor(
    name="Docker Scout",
    languages=DOCKERFILE_ONLY,
    how="docker scout cves <image> (or docker/scout-action)",
    audits=when(starts(("docker", "scout", "cves"), ("docker", "scout", "quickview")), audited),
)
GRYPE_ACTION = Action(
    name="anchore/scan-action",
    runs=lambda inputs: (("grype", inputs.get("image") or inputs.get("path") or inputs.get("sbom") or "."),),
)


def _scout_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`docker/scout-action` runs each comma-separated `command` (default `quickview`) on its `image`."""
    commands = inputs.get("command", "quickview").split(",")
    return tuple(("docker", "scout", command.strip(), inputs.get("image", "")) for command in commands)


SCOUT_ACTION = Action(name="docker/scout-action", runs=_scout_action)
# Building the image shows a job works with Docker (`Ecosystem.ci_programs`).
BUILD_PUSH_ACTION = Action(
    name="docker/build-push-action",
    runs=lambda inputs: (
        (
            "docker",
            "buildx",
            "build",
            *(("--file", file) if (file := inputs.get("file")) else ()),
            inputs.get("context", "."),
        ),
    ),
)


# --- base images ----------------------------------------------------------------------------------------------------


def base_images(text: str) -> Iterator[tuple[str, str, Instruction]]:
    """Each image a `FROM` builds from, as written and with its global `ARG`s' defaults filled in, except `scratch`
    and earlier stages. An `ARG` with no default is given when the image is built: it fills nothing in."""
    found = list(instructions(text))
    # Global `ARG`s come before the first `FROM`; later ones belong to their stage.
    head = itertools.takewhile(lambda instruction: instruction.keyword != "FROM", found)
    defaults = (_argument(instruction.arguments) for instruction in head if instruction.keyword == "ARG")
    arguments = {name: default for name, default in defaults if default}
    stages: set[str] = set()
    for instruction in found:
        if instruction.keyword != "FROM" or not (words := instruction.arguments.split()):
            continue
        if len(words) >= 3 and words[-2].upper() == "AS":
            stages.add(words[-1].lower())
        image = _ARGUMENT.sub(lambda name: arguments.get(name["name"], name[0]), words[0])
        if image.lower() not in stages and image != "scratch":
            yield words[0], image, instruction


def _argument(arguments: str) -> tuple[str, str]:
    """An `ARG`'s name and default (`VARIANT="focal"`), unquoted."""
    name, _, default = arguments.strip().partition("=")
    return name.strip(), default.strip().strip("'\"")


# `$NAME` or `${NAME}`, filled in from a global `ARG`'s default.
_ARGUMENT = re.compile(r"\$\{?(?P<name>\w+)\}?")


def _dockerfile_images(context: Context) -> Iterator[Fact]:
    """Each base image, and each versioned as written as `Reused`: an updater can't move `ubuntu:${VARIANT}`."""
    for path in dockerfiles(context):
        for written, image, instruction in base_images(context.project.read_text(path)):
            origin = Origin(path=path, span=instruction.span)
            yield BaseImage(origin=origin, reference=image)
            if versioned_image(written):
                yield Reused(origin=origin, kind=DOCKERFILE_IMAGES, reference=written)


DOCKERFILE_IMAGES_READER = SettingsReader(name="Dockerfile base images", files=(), read_project=_dockerfile_images)
