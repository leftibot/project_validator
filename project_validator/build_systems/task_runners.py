"""What the task runners (just, mise, pixi) share (#863): the words after their options, the nearest file up from
where they run, `{{ name }}` interpolation, and running a task after its dependencies, each once."""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Iterable, Iterator
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.facts.expansion import found_at

# `{{ name }}`; the expression may be anything just computes (`env_var("X")`), which no value names.
# just's `{{ expression }}`: any is interpolated, and only a variable's name is known.
JUST_INTERPOLATION = re.compile(r"\{\{\s*(?P<expression>[^{}]*?)\s*\}\}")
# pixi's: only an argument's `{{ name }}` is; other template expressions stay as written.
PIXI_INTERPOLATION = re.compile(r"\{\{\s*(?P<expression>[\w-]+)\s*\}\}")


def runner_words(words: Iterable[str], with_values: Container[str]) -> tuple[list[str], dict[str, str]]:
    """The task and its arguments after a runner's options (`mise run -j 4 test x`: `test`, `x`), and the values of
    the options `with_values` (`--cd=dir` or `--cd dir`). `--` ends the options."""
    options: dict[str, str] = {}
    rest = iter(words)
    for word in rest:
        if word == "--":
            break
        name, equals, value = word.partition("=")
        if name in with_values:
            options[name] = value if equals else next(rest, "")
        elif not word.startswith("-"):
            return [word, *rest], options
    return list(rest), options


def nearest_up(
    context: Context, directory: str | None, names: Iterable[str], accept: Callable[[str], bool] = lambda _: True
) -> str | None:
    """The first of `names` that `accept`s, in `directory` or the nearest folder above it in the project."""
    names = tuple(names)
    working = PurePosixPath(directory) if directory else PurePosixPath()
    for folder in (working, *working.parents):
        for name in names:
            if (found := found_at(context, str(folder), [name])) is not None and accept(found):
                return found
    return None


def interpolated(text: str, values: dict[str, str | None], pattern: re.Pattern[str]) -> str | None:
    """`text` with each `{{ name }}` that `pattern` matches replaced by its value; None when one has none (unset, or
    computed)."""
    if any(values.get(match["expression"]) is None for match in pattern.finditer(text)):
        return None
    return pattern.sub(lambda match: values[match["expression"]] or "", text)


def dependencies_first[T](
    name: str,
    given: list[str],
    *,
    known: Container[str],
    dependencies: Callable[[str], Iterable[str]],
    run: Callable[[str, list[str]], Iterable[T]],
    visited: set[str],
) -> Iterator[T]:
    """What task `name` runs with the arguments `given`, after its `known` dependencies (with none), each once."""
    if name in visited or name not in known:
        return
    visited.add(name)
    for dependency in dependencies(name):
        yield from dependencies_first(dependency, [], known=known, dependencies=dependencies, run=run, visited=visited)
    yield from run(name, given)


__all__ = [
    "JUST_INTERPOLATION",
    "PIXI_INTERPOLATION",
    "dependencies_first",
    "interpolated",
    "nearest_up",
    "runner_words",
]
