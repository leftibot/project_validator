"""Pinning policy: every reusable step is pinned to a full commit, so a moved tag or branch cannot change it.

With `allow_official_tags`, GitHub's own actions may be pinned to tags.
"""

from __future__ import annotations

from project_validator.core import Detail, Result
from project_validator.questions import Answer
from project_validator.questions.pinning import (
    ARGUMENT,
    ARGUMENT_TAG,
    BRANCH,
    MADE_UP,
    SHORT,
    TAG,
    UNPINNED,
    PinningAnswer,
    Reference,
)
from project_validator.words import every, share

HINT = (
    "pin each action to the full commit of its release, e.g. actions/checkout@<40-character SHA> # v4.2.2; "
    "Dependabot and Renovate keep such pins up to date"
)
DOCKER_HINT = "pin each docker:// image to its digest, e.g. docker://alpine:3.20@sha256:<digest>"
IMAGE_HINT = (
    "pin each base image to its digest, e.g. FROM ubuntu:24.04@sha256:<digest>; Dependabot's and Renovate's docker "
    "updates keep such pins up to date"
)


def judge_pinning(answer: PinningAnswer, *, allow_unknown: bool, allow_official_tags: bool = False) -> Result:
    """Unpinned, branch or made-up pins and what a build argument gives fail; tags warn; all commits (digests, for
    base images) pass. Never unknown: references are read as written."""
    del allow_unknown
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped("no CI configuration with reusable steps, and no Dockerfile base image")
    loose = [found for found in answer.loose() if not (allow_official_tags and found.how == TAG and found.official)]
    listed = [Detail.at(f"{found.path}: {found.reference} ({found.how})", found.origin) for found in loose]
    # The kinds without their last `s`: one reference is of one kind, and the plural of several adds the `s` back.
    count, kind, pin = len(answer.references), _steps(answer.references)[:-1], _pin(answer.references)
    hints = _hints(loose)
    some = f"{share(len(loose), count, kind)} {'is' if len(loose) == 1 else 'are'}"
    if any(found.how in (UNPINNED, BRANCH, MADE_UP, ARGUMENT_TAG, ARGUMENT) for found in loose):
        return Result.failed(f"{some} not pinned to a {pin}", *listed, *hints)
    if any(found.how == SHORT for found in loose):  # an abbreviated SHA is not immutable either (#891)
        full = pin.replace("commit", "full commit SHA")
        return Result.warned(f"{some} not pinned to a {full}", *listed, *hints, cause="core-only")
    if loose:
        return Result.warned(f"{some} pinned to a tag rather than a {pin}", *listed, *hints, cause="core-only")
    if not count:
        return Result.passed("CI uses no actions from other repositories")
    return Result.passed(f"{every(count, kind)} {'is' if count == 1 else 'are'} pinned to a {pin}")


def _steps(references: tuple[Reference, ...]) -> str:
    """Name the references: actions, reusable workflows (`owner/repo/.github/workflows/w.yml@ref`), base images."""
    workflows = {_WORKFLOW in found.reference for found in references if not found.image}
    kinds = [
        *(["actions"] if False in workflows or not references else []),
        *(["reusable workflows"] if True in workflows else []),
        *(["base images"] if any(found.image for found in references) else []),
    ]
    return " and ".join(kinds) if len(kinds) < 3 else f"{kinds[0]}, {kinds[1]} and {kinds[2]}"


def _pin(references: tuple[Reference, ...]) -> str:
    """What each is pinned to when pinned: a commit, or an image's digest."""
    digests = {found.digest for found in references}
    return {frozenset({True}): "digest", frozenset({True, False}): "commit or digest"}.get(frozenset(digests), "commit")


def _hints(loose: list[Reference]) -> tuple[str, ...]:
    """How to pin what is loose: actions to commits, images (`docker://` steps, base images) to digests."""
    steps = any(not found.digest for found in loose)
    docker = any(found.digest and not found.image for found in loose)
    images = any(found.image for found in loose)
    return (*((HINT,) if steps else ()), *((DOCKER_HINT,) if docker else ()), *((IMAGE_HINT,) if images else ()))


_WORKFLOW = "/.github/workflows/"


__all__ = ["DOCKER_HINT", "HINT", "IMAGE_HINT", "judge_pinning"]
