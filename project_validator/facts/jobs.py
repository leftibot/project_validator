"""What each CI job builds with: OS, compilers, toolchains and build configurations, derived from `CiJob` and
`Command` facts."""

from __future__ import annotations

from dataclasses import dataclass

from project_validator.build_configurations import BuildConfiguration
from project_validator.facts import Fact


@dataclass(frozen=True, slots=True, order=True, kw_only=True)
class Toolchain:
    """A language toolchain a CI job runs with, e.g. Python 3.14 or Rust nightly."""

    language: str
    version: str

    def __str__(self) -> str:
        return f"{self.language} {self.version}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Job(Fact):
    """One CI job as it runs, with its OS, compilers, toolchains and build configurations.

    `job` is the `CiJob` id. `default_compiler` marks a job that names no C or C++ compiler and gets the runner's
    default. `fortran_compilers` are those it names for Fortran alone (gfortran; upstream #777).
    """

    job: str
    name: str
    os: str
    compilers: frozenset[str]
    fortran_compilers: frozenset[str] = frozenset()
    configurations: frozenset[BuildConfiguration] = frozenset()
    toolchains: frozenset[Toolchain] = frozenset()
    # Labels of the ecosystems the job builds with or runs (see `Ecosystem.used_by`).
    ecosystems: frozenset[str] = frozenset()
    # Service container images (`postgres:16`): what a database project is tested against.
    services: frozenset[str] = frozenset()
    default_compiler: bool = False
    heuristic: bool = False


__all__ = ["Job", "Toolchain"]
