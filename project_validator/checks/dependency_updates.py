"""An updater (e.g. Dependabot, Renovate) updates each unit's package dependencies (upstream #581) and the
versioned references CI and pre-commit reuse (upstream #623)."""

from __future__ import annotations

from dataclasses import replace

from project_validator.core import Check, Context, Placed, Result, Status
from project_validator.facts.dependencies import known_package_managers
from project_validator.judging import answered_check, combined
from project_validator.policy.updates import judge_reused, judge_updates
from project_validator.questions.updates import configured, reused_answers
from project_validator.questions.updates import dependency_updates as updates_answers

PACKAGES = "packages"


def _languages() -> frozenset[str]:
    return frozenset().union(*(manager.languages for manager in known_package_managers()))


def _nothing_configured(places: tuple[Placed, ...]) -> Result:
    """One failure for a project with no updater, listing each place's needs once."""
    judged = [place.result for place in places if place.result.status is not Status.SKIP]
    details = dict.fromkeys(detail for result in judged for detail in result.details)
    return Result.failed(judged[0].message, *details)


def _with_reused(packages: Check) -> Check:
    """`packages`, plus each kind of reference CI and pre-commit reuse, judged as one place at the root."""

    def run(context: Context) -> Result:
        units = packages.run(context)
        allow_unknown = context.options.allow_unknown
        reused = {
            answer.language: judge_reused(answer, allow_unknown=allow_unknown)
            for answer in reused_answers(context.facts)
        }
        if not reused:
            return units
        judged_units = units.status is not Status.SKIP
        places = (
            *(units.places if judged_units else ()),
            *(Placed(ecosystem=kind, unit=".", result=result) for kind, result in reused.items()),
        )
        if not configured(context.facts).updaters and any(
            place.result.status in {Status.WARN, Status.FAIL} for place in places
        ):
            return replace(_nothing_configured(places), places=places)
        results = {PACKAGES: units, **reused} if judged_units else reused
        return replace(combined(results, label=lambda key, _: key, none=""), places=places)

    return replace(packages, run=run, languages_from=lambda: frozenset())


dependency_updates = _with_reused(
    answered_check(
        name="dependency-updates",
        description="Automated dependency updates cover each unit's dependencies and what CI and pre-commit reuse",
        languages=_languages,
        answers=updates_answers,
        judge=judge_updates,
    )
)
