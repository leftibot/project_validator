"""The platforms question: per language, which OSes and toolchains (compilers or versions) CI runs on, and which build
configurations each builds."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from project_validator.build_configurations import BuildConfiguration
from project_validator.build_systems.cmake.build import unread_preset
from project_validator.build_systems.cmake.presets import preset_read
from project_validator.ci import heuristic_notes
from project_validator.core import Detail
from project_validator.ecosystems import registered
from project_validator.facts import CiConfiguration, Command, Facts, resolved
from project_validator.facts.axes import ToolchainAxis, axis_of
from project_validator.facts.jobs import Job
from project_validator.job_configurations import configurations
from project_validator.questions import Answer, LanguageAnswers, Question, answer_dict, language_wide, unread_commands

type Platform = tuple[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class PlatformAnswer:
    """A language's CI jobs, the (OS, toolchain) platforms they run on with their build configurations, OSes of jobs
    naming no toolchain, jobs on a runner of unknown OS, and notes on CI read only heuristically."""

    language: str
    unit: str
    axis: ToolchainAxis
    answer: Answer
    jobs: tuple[str, ...]
    platforms: tuple[tuple[Platform, frozenset[BuildConfiguration]], ...]
    notes: tuple[str, ...]
    unversioned: tuple[str, ...] = ()
    unplaced: int = 0
    # Jobs and matrices not read, which may add platforms; and with commands not read, which may add build types. A
    # command runs on its job's OS, and a toolchain counts by what is known to run (G4).
    unread_jobs: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            axis=self.axis.noun,
            platforms=[
                {"os": os, self.axis.noun: toolchain, "configurations": sorted(map(str, configurations))}
                for (os, toolchain), configurations in self.platforms
            ],
            notes=list(self.notes),
        )


def _placed(
    jobs: tuple[Job, ...], axis: ToolchainAxis, facts: Facts
) -> tuple[dict[Platform, set[BuildConfiguration]], set[str], int]:
    """The configurations each platform builds, OSes of jobs naming no toolchain, and how many jobs run on a runner
    of unknown OS."""
    found: defaultdict[Platform, set[BuildConfiguration]] = defaultdict(set)
    unversioned: set[str] = set()
    unplaced = 0
    for job in jobs:
        toolchains = axis.toolchains(job, facts)
        if job.os == "unknown":
            unplaced += 1
            continue
        if not toolchains:
            unversioned.add(job.os)
        for toolchain in toolchains:
            found[(job.os, toolchain)] |= configurations(job, facts)
    return found, unversioned, unplaced


def _of_language(job: Job, language: str, axis: ToolchainAxis, facts: Facts) -> bool:
    """Whether a job uses one of the language's ecosystems or toolchains; housekeeping jobs belong to no language
    (upstream #227)."""
    labels = {ecosystem.label for ecosystem in registered() if language in ecosystem.languages}
    return bool(job.ecosystems & labels) or bool(axis.toolchains(job, facts))


def platform_answer(language: str, facts: Facts) -> PlatformAnswer | None:
    """Where CI runs `language`'s own jobs; None when no axis covers it, NO when there is no CI."""
    axis = axis_of(language, facts)
    if axis is None:
        return None
    jobs = tuple(job for job in facts.of(Job) if _of_language(job, language, axis, facts))
    found, unversioned, unplaced = _placed(jobs, axis, facts)
    notes = heuristic_notes(facts)
    return PlatformAnswer(
        language=language,
        unit=".",
        axis=axis,
        answer=Answer.YES if facts.of(CiConfiguration) else Answer.NO,
        jobs=tuple(_described(job, axis, facts) for job in jobs),
        platforms=tuple((platform, frozenset(configurations)) for platform, configurations in sorted(found.items())),
        notes=notes,
        unversioned=tuple(sorted(unversioned)),
        unplaced=unplaced,
        # A job or matrix not read is of no one language.
        unread_jobs=unread_commands(facts, hiding=("jobs", "matrix")),
        unknowns=(
            *unread_commands(facts, hiding=("jobs", "commands", "matrix"), language=language),
            *_unread_presets(jobs, facts),
        ),
    )


def _unread_presets(jobs: tuple[Job, ...], facts: Facts) -> tuple[str, ...]:
    """The configures of `jobs` whose build type a preset that is not read may set (#767)."""
    names = {job.job for job in jobs}
    return tuple(
        dict.fromkeys(
            Detail.at(f"the build type preset {preset} sets (`{' '.join(argv)}`)", command.origin)
            for command in facts.of(Command)
            if command.job in names
            and (preset := unread_preset(argv := resolved(command)))
            and not preset_read(facts, preset)
        )
    )


def _described(job: Job, axis: ToolchainAxis, facts: Facts) -> str:
    toolchains = ", ".join(sorted(axis.toolchains(job, facts))) or f"no {axis.noun}"
    suffix = " (runner default)" if axis.runner_default(job) else ""
    return Detail.at(f"{job.name}: {job.os} / {toolchains}{suffix}", job.origin)


def platform_answers(language: str, facts: Facts) -> LanguageAnswers[PlatformAnswer]:
    return language_wide(language, facts, lambda: platform_answer(language, facts))


PLATFORMS_QUESTION = Question(
    name="platforms",
    description="On which OSes and toolchains does CI run each language, building which configurations?",
    answer=platform_answers,
)

__all__ = ["PLATFORMS_QUESTION", "Platform", "PlatformAnswer", "platform_answer", "platform_answers"]
