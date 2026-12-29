"""Docker's `vcs-ignore`: each Dockerfile's build context has a `.dockerignore`; one without fails, as a project
without a version control ignore file does."""

from __future__ import annotations

from emptyproof.core import Detail, Result
from emptyproof.questions import Answer
from emptyproof.questions.docker_ignore import DockerIgnoreAnswer
from emptyproof.words import share

HINT = "add a .dockerignore to each build context, so that .git, secrets and build trees stay out of the image"


def docker_ignore_result(answer: DockerIgnoreAnswer) -> Result:
    """The result for Dockerfiles' build contexts: one without a .dockerignore fails."""
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped("no Dockerfile")
    count = len(answer.dockerfiles)
    lacking = [(path, contexts) for path, contexts in answer.dockerfiles if contexts]
    if not lacking:
        each = "1 Dockerfile" if count == 1 else f"each of {count} Dockerfiles"
        return Result.passed(f"{each} builds in a context with a .dockerignore")
    build = "builds" if len(lacking) == 1 else "build"
    return Result.failed(
        f"{share(len(lacking), count, 'Dockerfile')} {build} in a context without a .dockerignore",
        *(Detail(f"{path}: no .dockerignore in {contexts}", file=path) for path, contexts in lacking),
        HINT,
    )


__all__ = ["HINT", "docker_ignore_result"]
