"""Which sanitizers each language asks for are used, and, for code only some platforms build, what its toolchains can
run and what CI jobs on those platforms run (docs/rules.md, Sanitizers, #694). `#ifdef` blocks in shared files are
judged with the shared code."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, fields

from project_validator import policy_tables
from project_validator.build_configurations import UNNAMED, supported_anywhere, supported_sanitizers
from project_validator.c_family.sanitizers import FLAG_NAMES, threaded
from project_validator.facts import Facts
from project_validator.facts.build import BuildTarget
from project_validator.facts.conditions import COMPILERS, EMSCRIPTEN, OTHER, known_value
from project_validator.facts.jobs import Job
from project_validator.facts.paths import directory_of
from project_validator.facts.practices import PracticeName
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.tools import owner
from project_validator.job_configurations import job_sanitizers
from project_validator.questions import LanguageAnswers, Question
from project_validator.questions.practices import PracticeAnswer, practice_answers
from project_validator.questions.reach import product_files
from project_validator.words import together

_POLICY = policy_tables.load("platform_code")


@dataclass(frozen=True, slots=True, kw_only=True)
class PlatformCode:
    """A unit's `files` only `platforms` build; the sanitizers its toolchains can run (`supported`) and CI jobs on
    those platforms run (`ran`), by their `-fsanitize=` names, and those supported and asked but not run (`missing`).
    `unknown`: a job on an OS not known runs sanitizers, so it may reach the code. `unrun`: no job runs on its other
    platforms, so neither its toolchain nor what that supports is known. `share`: its part of the unit's lines."""

    platforms: frozenset[str]
    files: tuple[str, ...]
    supported: frozenset[str]
    ran: frozenset[str]
    missing: frozenset[str]
    unknown: bool = False
    unrun: bool = False
    share: float = 0.0

    @property
    def where(self) -> str:
        """The platforms, as a sentence names them."""
        named = sorted(self.platforms - {OTHER})
        return together([*named, *(["other platforms"] if OTHER in self.platforms else [])])

    @property
    def shown(self) -> str:
        """The code, as a result names it: `code only windows builds (src/win32.cpp)`."""
        verb = "build" if len(self.platforms) > 1 or OTHER in self.platforms else "builds"
        return f"code only {self.where} {verb} ({', '.join(self.files)})"

    @property
    def reached(self) -> bool:
        """Whether a sanitizer its toolchains run runs in a CI job on its platforms (one not named may be any)."""
        return bool(self.ran & self.supported) or UNNAMED in self.ran

    def as_dict(self) -> dict[str, object]:
        return {
            "platforms": sorted(self.platforms),
            "files": list(self.files),
            "supported": sorted(self.supported),
            "ran": sorted(self.ran),
            "missing": sorted(self.missing),
            "unknown": self.unknown,
            "unrun": self.unrun,
            "share": self.share,
        }


def sanitizer_names(names: Iterable[str]) -> list[str]:
    """`-fsanitize=` names, in order, as a result shows them (`AddressSanitizer`)."""
    return [FLAG_NAMES[name] for name in sorted(names)]


# What a job's OS is when CI names none it knows (a self-hosted runner).
_UNKNOWN_OS = "unknown"


def _on(job: Job, platform: str) -> bool:
    """Whether `job` builds for `platform`, as the build names platforms: an OS it does not name (FreeBSD) is its
    "other" (#694)."""
    if platform == EMSCRIPTEN:
        return EMSCRIPTEN in job.compilers
    return job.os != _UNKNOWN_OS and known_value("platforms", job.os) == platform


def _supported(platforms: frozenset[str], jobs: Iterable[Job]) -> frozenset[str]:
    """What the compilers CI builds for `platforms` with (not Emscripten's own) can run on their jobs' OS; where no job
    builds for one, what any compiler but Emscripten, whose builds are a platform of their own, can run there."""
    jobs = tuple(jobs)
    found = set(supported_anywhere(EMSCRIPTEN) if EMSCRIPTEN in platforms else ())
    for platform in platforms - {EMSCRIPTEN}:
        pairs = {(compiler, job.os) for job in jobs if _on(job, platform) for compiler in job.compilers}
        pairs = pairs or {(compiler, platform) for compiler in COMPILERS}
        found.update(
            name for compiler, os in pairs if compiler != EMSCRIPTEN for name in supported_sanitizers(compiler, os)
        )
    return frozenset(found)


def _code(
    platforms: frozenset[str], files: list[str], asked: frozenset[str], facts: Facts, share: float
) -> PlatformCode:
    jobs = facts.of(Job)
    supported = _supported(platforms, jobs)
    on = [job for job in jobs if any(_on(job, platform) for platform in platforms)]
    ran = frozenset().union(*(job_sanitizers(job, facts) for job in on))
    unknown = any(job.os == _UNKNOWN_OS and job_sanitizers(job, facts) for job in jobs)
    missing = (asked & supported) - ran if UNNAMED not in ran else frozenset()
    unrun = not supported and OTHER in platforms and not on
    return PlatformCode(
        platforms=platforms,
        files=tuple(files),
        supported=supported,
        ran=ran,
        missing=missing,
        unknown=unknown,
        unrun=unrun,
        share=share,
    )


def platform_code(language: str, unit: str, facts: Facts) -> tuple[PlatformCode, ...]:
    """The unit's code of `language` only some platforms build, by the platforms that build it."""
    languages = {source.path: source.language for source in facts.of(SourceFile)}
    units = tuple(found.directory for found in facts.of(Unit))
    grouped: dict[frozenset[str], dict[str, None]] = {}  # each file once, however many targets build it
    for target in facts.of(BuildTarget):
        for path, platforms in target.platform_sources:
            if languages.get(path) == language and owner(directory_of(path), units) == unit:
                grouped.setdefault(platforms, {}).setdefault(path)
    asked = frozenset(_POLICY["asked"]) | frozenset(_POLICY["threaded"] if threaded(facts, (language, unit)) else ())
    lines = {source.path: source.lines for source in product_files(language, unit, facts)}
    total = sum(lines.values())
    return tuple(
        _code(platforms, list(files), asked, facts, _share(sum(lines.get(path, 0) for path in files), total))
        for platforms, files in grouped.items()
    )


def _share(lines: int, total: int) -> float:
    """Code's part of its unit's `total` lines (its own among them): a line at least, as a breaching file holds one
    (#937)."""
    return max(lines, 1) / total if total else 1.0


@dataclass(frozen=True, slots=True, kw_only=True)
class SanitizerAnswer(PracticeAnswer):
    """The sanitizers practice's answer, with the unit's code only some platforms build."""

    platform_code: tuple[PlatformCode, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {**PracticeAnswer.as_dict(self), "platform_code": [code.as_dict() for code in self.platform_code]}


_PRACTICE_ANSWERS = practice_answers(PracticeName.SANITIZERS)


def _with_platform_code(answer: PracticeAnswer, facts: Facts) -> SanitizerAnswer:
    given = {field.name: getattr(answer, field.name) for field in fields(answer)}
    return SanitizerAnswer(**given, platform_code=platform_code(answer.language, answer.unit, facts))


def sanitizer_answers(language: str, facts: Facts) -> LanguageAnswers[SanitizerAnswer]:
    """The sanitizers practice's answers, each with its unit's code only some platforms build."""
    found = _PRACTICE_ANSWERS(language, facts)
    return LanguageAnswers(
        language=found.language,
        units=tuple(_with_platform_code(answer, facts) for answer in found.units),
        auxiliary=found.auxiliary,
        apart=tuple((_with_platform_code(answer, facts), named) for answer, named in found.apart),
    )


SANITIZERS_QUESTION = Question(
    name=PracticeName.SANITIZERS,
    description="Which of the sanitizers each language asks for are used in some configuration?",
    answer=sanitizer_answers,
)

__all__ = [
    "SANITIZERS_QUESTION",
    "PlatformCode",
    "SanitizerAnswer",
    "platform_code",
    "sanitizer_answers",
    "sanitizer_names",
]
