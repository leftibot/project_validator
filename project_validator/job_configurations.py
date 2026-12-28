"""The build configurations a CI job builds, with every sanitizer each runs: those its commands switch on (in the
`Job` fact) and those the build files' options turn on for its OS, compilers, build type and `-D` definitions (read
after the jobs, so added here)."""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping

from project_validator.build_configurations import BuildConfiguration, named_sanitizers
from project_validator.build_systems.cmake.build import cmake_configures, configured_directories
from project_validator.build_systems.cmake.evaluation import LISTS_FILE
from project_validator.build_systems.cmake.settled import Build, applies_in, job_definitions, may_hold
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import positional, program
from project_validator.facts.build import Applies, BuildSetting, BuildTarget, CompilerOption
from project_validator.facts.conditions import COMPILERS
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
        builds = (Build.of(compiler, job.os, configuration.build_type) for compiler in job.compilers)
        found = set(configuration.sanitizers).union(*(option_sanitizers(facts, build, values) for build in builds))
        return BuildConfiguration(build_type=configuration.build_type, sanitizers=tuple(sorted(found)))

    return frozenset(map(added, job.configurations))


def job_sanitizers(job: Job, facts: Facts) -> frozenset[str]:
    """Every sanitizer `job` runs, by its `-fsanitize=` name: those its commands switch on and its configurations add,
    and, where it configures CMake or sets up Meson, those that build's files turn on for its OS and compilers (any,
    where it names none), behind switches it may turn on (#694)."""
    from project_validator.c_family.sanitizers import option_sanitizers  # the C family reads the facts modules

    commands = [resolved(command) for command in facts.of(Command) if command.job == job.job]
    found = set(named_sanitizers(" ".join(argv) for argv in commands))
    found.update(name for configuration in configurations(job, facts) for name in configuration.sanitizers)
    systems = {system for argv in commands for system in _built_with(argv)}
    values = job_definitions(job.job, facts)
    builds = [Build.of(compiler, job.os) for compiler in job.compilers or COMPILERS]
    if "CMake" in systems:
        found.update(*(option_sanitizers(facts, build, values) for build in builds))
    return frozenset(found | _set_in_builds(facts, systems, builds, values))


def _built_with(argv: tuple[str, ...]) -> Iterator[str]:
    """The build system a command configures (CMake) or sets up (Meson), reading its build files."""
    if cmake_configures(argv):
        yield "CMake"
    if program(argv) == "meson" and positional(argv)[0][:1] == ["setup"]:
        yield "Meson"


def _set_in_builds(
    facts: Facts, systems: set[str], builds: list[Build], definitions: Mapping[str, str]
) -> frozenset[str]:
    """The sanitizers the build files of `systems` turn on in one of `builds`, configured with `definitions`."""
    found: set[str] = set()
    for system, applies, text in _set(facts):
        held = (
            applies_in(applies, build) and may_hold(applies.requires, build, definitions, facts) for build in builds
        )
        if system in systems and any(held):
            found.update(named_sanitizers((text,)))
    return frozenset(found)


def _set(facts: Facts) -> Iterator[tuple[str, Applies, str]]:
    """The build files' compiler options and Meson's `b_sanitize`, each with its build system, where it applies, and
    its text."""
    for option in facts.of(CompilerOption):
        yield option.build_system, option.applies, option.option
    for setting in facts.of(BuildSetting):
        if setting.name == "b_sanitize":
            yield setting.build_system, setting.applies, f"b_sanitize={setting.value}"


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
    builds = [Build.of(compiler, job.os, build_type) for compiler in job.compilers for build_type in types]
    return not builds or any(may_hold(needed, build, values, facts) for build in builds for needed in requires)


__all__ = ["configurations", "configured", "may_build"]
