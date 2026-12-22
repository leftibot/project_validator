"""The build configurations a CI job builds, with every sanitizer each runs: those its commands switch on (in the
`Job` fact) and those the build files' options turn on for its OS, compilers, build type and `-D` definitions (read
after the jobs, so added here)."""

from __future__ import annotations

import posixpath

from project_validator.build_configurations import BuildConfiguration
from project_validator.build_systems.cmake.build import cmake_configures, configured_directories
from project_validator.build_systems.cmake.evaluation import LISTS_FILE
from project_validator.build_systems.cmake.settled import Build, job_definitions, may_hold
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.build import BuildTarget
from project_validator.facts.jobs import Job
from project_validator.facts.paths import directory_of
from project_validator.facts.structure import BuildFile
from project_validator.facts.tools import within


def configurations(job: Job, facts: Facts) -> frozenset[BuildConfiguration]:
    """`job`'s configurations, each with the sanitizers its build options turn on added."""
    from project_validator.c_family.sanitizers import option_sanitizers  # the C family reads the facts modules

    if not any(command.job == job.job and cmake_configures(resolved(command)) for command in facts.of(Command)):
        return job.configurations
    values = job_definitions(job.job, facts)

    def added(configuration: BuildConfiguration) -> BuildConfiguration:
        builds = (
            Build(compiler=compiler, platform=job.os, configuration=configuration.build_type)
            for compiler in job.compilers
        )
        found = set(configuration.sanitizers).union(*(option_sanitizers(facts, build, values) for build in builds))
        return BuildConfiguration(build_type=configuration.build_type, sanitizers=tuple(sorted(found)))

    return frozenset(map(added, job.configurations))


def may_build(target: BuildTarget, facts: Facts) -> bool:
    """Whether some CI build may build `target`: a job configures a CMake project that defines it (`target.roots`)
    with one of the sets of `target.requires` not settled the other way, or its compiler is not known. Also when
    what CI configures is not known: no job configures CMake, or one configures a folder that is not a CMake
    project as read, or one inside a project and at or above the target."""
    key = f"CI may build the {target.build_system} target {target.name}"
    return facts.shared(key, lambda: _may_build(target, facts))


def configured(target: BuildTarget, facts: Facts) -> bool:
    """Whether a CI job configures a CMake project that defines `target`."""
    return any(sources.intersection(target.roots) for sources in facts.once(_configures).values())


def _may_build(target: BuildTarget, facts: Facts) -> bool:
    configures = facts.once(_configures)
    tops = {root for built in facts.of(BuildTarget) for root in built.roots}
    for source in set().union(*configures.values()):
        if source is None or (source not in tops and within(target.directory, source)):
            return True
    jobs = [job for job in facts.of(Job) if configures.get(job.job, frozenset()).intersection(target.roots)]
    return not configures or any(_may_hold_in(job, target.requires, facts) for job in jobs)


def _configures(facts: Facts) -> dict[str, frozenset[str | None]]:
    """The folders each CI job configures with CMake, by job; None for one that holds no CMakeLists.txt as read
    (generated, outside the project, or a path not read): what it configures is not known."""
    lists = {directory_of(found.origin.path) for found in facts.of(BuildFile) if _is_lists(found)}
    found: dict[str, frozenset[str | None]] = {}
    for command in facts.of(Command):
        if cmake_configures(resolved(command)):
            named = configured_directories(command) & lists
            found[command.job] = found.get(command.job, frozenset()) | (named or {None})
    return found


def _is_lists(found: BuildFile) -> bool:
    return posixpath.basename(found.origin.path) == LISTS_FILE


def _may_hold_in(job: Job, requires: tuple[frozenset[str], ...], facts: Facts) -> bool:
    """Whether one of the sets `requires` may hold in a build of `job`; also when its compiler is not known."""
    values = job_definitions(job.job, facts)
    types: set[str | None] = {configuration.build_type for configuration in job.configurations} or {None}
    builds = [
        Build(compiler=compiler, platform=job.os, configuration=build_type)
        for compiler in job.compilers
        for build_type in types
    ]
    return not builds or any(may_hold(needed, build, values, facts) for build in builds for needed in requires)


__all__ = ["configurations", "configured", "may_build"]
