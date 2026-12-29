"""Toolchain axes: what varies between a language's CI jobs besides the OS (compilers, or toolchain versions).

A `compiled` language's CI must build each platform in every build configuration.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from emptyproof.components import known
from emptyproof.facts import Facts
from emptyproof.facts.jobs import Job


class _Versioned(Protocol):
    @property
    def language(self) -> str: ...

    @property
    def version(self) -> str: ...


def toolchain_versions(toolchains: Iterable[_Versioned], language: str) -> frozenset[str]:
    return frozenset(toolchain.version for toolchain in toolchains if toolchain.language == language)


def _never(_job: Job) -> bool:
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolchainAxis:
    """What varies between the CI jobs of some languages besides the OS.

    `of_job` reads it from a job; `runner_default` says whether a job uses the runner's default; `compiled` means the
    languages have build types.
    """

    languages: frozenset[str]
    noun: str
    of_job: Callable[[Job], frozenset[str]]
    runner_default: Callable[[Job], bool] = _never
    compiled: bool = False
    # Reads toolchains using the project's facts too, when the job alone does not tell (an sbt cross-build runs every
    # `crossScalaVersions`).
    of_job_in: Callable[[Job, Facts], frozenset[str]] | None = None
    # Whether the OS is also a platform axis. Not for a database project: its platforms are engine versions.
    operating_systems: bool = True
    # Whether the axis applies to this project, for axes of only some projects (browser JavaScript: engines, not
    # runtime versions); None for the default axis.
    applies: Callable[[Facts], bool] | None = None

    def plural(self) -> str:
        return f"{self.noun}s"

    def toolchains(self, job: Job, facts: Facts) -> frozenset[str]:
        """The job's toolchains, from the job and, where the axis reads them, the project's facts."""
        return self.of_job_in(job, facts) if self.of_job_in is not None else self.of_job(job)


def versions_axis(noun: str, toolchain: str, languages: frozenset[str], *, compiled: bool = False) -> ToolchainAxis:
    """An axis of the `toolchain` versions (Python, JDK) a job names; there is no runner default."""

    def of_job(job: Job) -> frozenset[str]:
        return toolchain_versions(job.toolchains, toolchain)

    return ToolchainAxis(languages=languages, noun=noun, of_job=of_job, compiled=compiled)


def known_axes() -> tuple[ToolchainAxis, ...]:
    """Every axis defined by the build systems, shared tools or profiles."""
    return known(ToolchainAxis)


def axis_of(language: str, facts: Facts) -> ToolchainAxis | None:
    """The language's axis for this project: one that applies to it, else the default."""
    axes = [axis for axis in known_axes() if language in axis.languages]
    applying = (axis for axis in axes if axis.applies is not None and axis.applies(facts))
    return next(applying, None) or next((axis for axis in axes if axis.applies is None), None)


def handled(*, compiled: bool = False) -> Callable[[], frozenset[str]]:
    """The languages some axis covers (with `compiled`, only those with build types)."""
    return lambda: frozenset().union(*(axis.languages for axis in known_axes() if axis.compiled or not compiled))


__all__ = ["ToolchainAxis", "axis_of", "handled", "known_axes", "toolchain_versions", "versions_axis"]
