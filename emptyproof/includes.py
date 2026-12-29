"""Following one file into another (an include, an `extends`, a reusable workflow, a subdirectory).

Before reading the next file, every reader asks the same questions here: is it a cycle, is the chain within the
reader's limit (`emptyproof.limits`), and does the project hold the file. A `Chain` is a file's provenance,
outermost first; a refusal says why (`Refused.reason`), to be reported as unknown.

CMake keeps its own stack (`build_systems.cmake.evaluation`): its limit also counts function calls, and a file that
includes itself is skipped, not reported, since the evaluation may not decide its guard. Meson reads each
`meson.build` once from the directory tree, which cannot cycle.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from emptyproof.limits import Limit


@dataclass(frozen=True, slots=True)
class Chain:
    """The files followed to reach the last one, outermost first."""

    paths: tuple[str, ...]

    @classmethod
    def start(cls, path: str) -> Chain:
        return cls((path,))

    @property
    def depth(self) -> int:
        """How many files were followed after the first."""
        return len(self.paths) - 1

    def __str__(self) -> str:
        return " → ".join(self.paths)


@dataclass(frozen=True, slots=True)
class Refused:
    """Why a file is not followed.

    `missing` means the project does not hold it, which a reader may expect (a generated file), unlike a cycle or a
    chain too deep, which are always worth reporting.
    """

    reason: str
    missing: bool = False


def _held(_path: str) -> bool:
    return True


def follow(
    chain: Chain, path: str, limit: Limit, exists: Callable[[str], bool] = _held, *, verb: str = "includes"
) -> Chain | Refused:
    """`chain` extended to `path`, or why not: a cycle (worded with `verb`), past `limit`, or not held (`exists`).

    Readers whose loader reports what it cannot read leave `exists` out.
    """
    if path in chain.paths:
        return Refused(f"{path} {verb} itself, through {chain}")
    if not limit.allows(chain.depth + 1):
        return Refused(limit.reason)
    if not exists(path):
        return Refused(f"{path} is not in the project", missing=True)
    return Chain((*chain.paths, path))


__all__ = ["Chain", "Refused", "follow"]
