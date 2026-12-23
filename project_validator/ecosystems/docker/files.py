"""The project's Dockerfiles, in configuration folders too (`.devcontainer/Dockerfile`), as the shells' scripts are
found; vendored ones are not the project's."""

from __future__ import annotations

from collections.abc import Iterator

from project_validator.core import Context
from project_validator.ecosystems.docker import DOCKERFILE
from project_validator.facts.roles import role
from project_validator.facts.structure import PRODUCT_HIDDEN, source_languages


def dockerfiles(context: Context) -> Iterator[str]:
    language = source_languages()
    for path in context.project.files(hidden=PRODUCT_HIDDEN):
        if language(path) == DOCKERFILE and role(path) != "vendored":
            yield path


__all__ = ["dockerfiles"]
