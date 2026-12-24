"""Scripts told by their shebang: a suffixless file (or one with an ambiguous suffix) whose `#!` names an
interpreter (docs/rules.md section 3: every language present is judged)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from pathlib import PurePosixPath

from project_validator.core import Project
from project_validator.facts.roles import role
from project_validator.tools.shell_scripts import interpreter


def by_shebang(
    names: Mapping[str, str], suffixes: tuple[str, ...] = ("",)
) -> Callable[[Project], Iterator[tuple[str, str]]]:
    """A `locate` probe: each file with one of `suffixes` whose shebang names an interpreter in `names` (`python3`),
    with that interpreter's language."""

    def locate(project: Project) -> Iterator[tuple[str, str]]:
        for path in project.files():
            if PurePosixPath(path).suffix not in suffixes or role(path) == "vendored":
                continue
            named = interpreter(project.read_head(path, 160))
            if named is not None and (language := names.get(named.rstrip("0123456789."))) is not None:
                yield path, language

    return locate


__all__ = ["by_shebang"]
