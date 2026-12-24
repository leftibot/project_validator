"""Tests exist and CI runs them. C or C++ another ecosystem's build compiles (a Python extension) is tested by that
ecosystem's tests (docs/rules.md section 4)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from project_validator import policy_tables
from project_validator.core import Result
from project_validator.ecosystems import registered
from project_validator.facts import Facts
from project_validator.facts.structure import Unit, host_built
from project_validator.facts.testing import TEST
from project_validator.judging import answered_check
from project_validator.policy.testing import judge_tests
from project_validator.questions import Answer, LanguageAnswers
from project_validator.questions.testing import tests
from project_validator.questions.tooling import ToolAnswer

_HOST_BUILDS = policy_tables.load("host_builds")


@dataclass(frozen=True, slots=True, kw_only=True)
class HostTested:
    """C or C++ in `unit` built by `host`'s build, whose `language` tests CI runs (`by`)."""

    language: str
    unit: str
    host: str
    host_language: str
    by: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {"language": self.language, "unit": self.unit, "host": self.host, "by": list(self.by)}


def _host_languages(systems: str) -> tuple[str, ...]:
    names = {name.strip() for name in systems.split(",")}
    return tuple(
        sorted(
            language
            for ecosystem in registered()
            if names & {system.name for system in ecosystem.build_systems}
            for language in ecosystem.languages
        )
    )


# Answers of two kinds (tool answers or HostTested): no one type argument fits both.
def _answers(language: str, facts: Facts) -> LanguageAnswers:  # type: ignore[type-arg]
    found = tests(language, facts)
    hosts = _hosts(facts)
    units = [_through_host(answer, language, hosts.get((answer.unit, language)), facts) for answer in found.units]
    return replace(found, units=tuple(units))


def _through_host(answer: ToolAnswer, language: str, host: str | None, facts: Facts) -> ToolAnswer:
    """A unit's answer, or the answer through its host when it has one and its own is not yes."""
    if host is None or answer.answer is Answer.YES or not (by_host := _host_answer(answer, host, facts)):
        return answer
    host_language, hosted = by_host
    if hosted.answer is not Answer.YES:
        return replace(hosted, language=language)
    by = tuple(hosted.providing())
    # A unit answered through its host takes the host's answer kind in the same list.
    return HostTested(  # type: ignore[return-value]
        language=language,
        unit=answer.unit,
        host=host,
        host_language=host_language,
        by=by,
    )


def _hosts(facts: Facts) -> dict[tuple[str, str], str]:
    """The build systems that build each (unit, language) into another ecosystem's package, joined."""
    hosts = host_built(facts)
    # A unit a native build and another ecosystem's build share: its native code is built into that ecosystem's
    # package (an approximation until the readers model `py.extension_module`).
    natives = set(_HOST_BUILDS["build_systems"])
    for unit in facts.of(Unit):
        others = [system for system in unit.build_systems if system not in natives]
        if others and set(unit.build_systems) & natives:
            for native in _HOST_BUILDS["languages"]:
                hosts.setdefault((unit.directory, native), ", ".join(others))
    return hosts


def _host_answer(answer: ToolAnswer, host: str, facts: Facts) -> tuple[str, ToolAnswer] | None:
    """The first host language whose answer for the unit settles it (its tests run, or are unknown); else None."""
    for host_language in _host_languages(host):
        hosted = next((a for a in tests(host_language, facts).units if a.unit == answer.unit), None)
        if hosted is not None and hosted.answer is Answer.YES:
            return host_language, hosted
        # The code has no tests of its own; the host has, and whether CI runs them is unknown.
        if (
            hosted is not None
            and hosted.unknowns
            and getattr(hosted, "defined", None)
            and not getattr(answer, "defined", None)
        ):
            # Whether the host's tests run is unknown, so whether they exercise this code is too.
            return host_language, hosted
    return None


def _judge(answer: object, *, allow_unknown: bool) -> Result:
    if isinstance(answer, HostTested):
        by = " and ".join(answer.by) or "its tests"
        return Result.passed(f"built into the {answer.host_language} package ({answer.host}), which {by} exercises")
    # The answer is a tool answer or a HostTested; judge_tests reads both.
    return judge_tests(answer, allow_unknown=allow_unknown)  # type: ignore[arg-type]


def _has_tests(answer: object) -> bool:
    """Whether a unit's tests answer finds tests, unread ones, or fixture test files."""
    found = answer.definitions() if isinstance(answer, ToolAnswer) else ()
    return bool(found or getattr(answer, "unknown_definitions", ()) or getattr(answer, "fixtures", ()))


tests_run = answered_check(
    name="tests-run",
    description="Tests exist (registered with CTest or Meson for C and C++) and CI runs them",
    aspect=TEST,
    answers=_answers,
    judge=_judge,
    aliases=("ctest-runs",),
    # An auxiliary unit (e.g. a cargo-fuzz crate) is judged only if it has tests (upstream #230) or fixture test
    # files, to say so (upstream #482).
    auxiliary_unit=lambda answer: isinstance(answer, HostTested) or _has_tests(answer),
)
