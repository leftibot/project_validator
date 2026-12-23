"""Dependency updates policy: an automated updater updates each unit's dependencies and its CI and pre-commit
references.

Not updated only warns (advice more than a defect, upstream #581). What no updater can update is skipped.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace

from project_validator.core import Detail, Result, itemized
from project_validator.policy import both, either, skipped_or_unknown
from project_validator.questions.updates import (
    PRE_COMMIT_CI,
    Configured,
    ReusedAnswer,
    Updatable,
    UpdatesAnswer,
    off_by_default,
    updated_by,
)
from project_validator.tools.updaters import DEPENDABOT, RENOVATE, SCALA_STEWARD

NOTHING = "no automated dependency updates configured"
_UPDATES_NOTHING = "{path} has no `updates` entries, so it updates nothing"


def _dependabot_directory(directory: str) -> str:
    return "/" if directory == "." else f"/{directory}"


def _quoted(names: Iterable[str]) -> str:
    return either(f"`{name}`" for name in names)


def _ways(subject: str, directories: tuple[str, ...], found: Configured) -> Iterator[tuple[str, str]]:
    """Each updater that can update `subject` in `directories`, with how to set it up."""
    can = updated_by(subject)
    if names := can.get(DEPENDABOT):
        where = both(f"`{_dependabot_directory(directory)}`" for directory in directories)
        entry = f"an entry for {_quoted(names)} in {where}"
        if switched := found.switched_off(subject, directories):
            yield DEPENDABOT, f"switch on Dependabot's {both(switched)}"
            return
        yield (
            DEPENDABOT,
            (
                f"add {entry} to the Dependabot configuration"
                if found.configures(DEPENDABOT)
                else f"add .github/dependabot.yml with {entry}"
            ),
        )
    if managers := can.get(RENOVATE):
        turn_on = f"turn on Renovate's {_quoted(managers)} manager"
        if found.configures(RENOVATE):
            yield RENOVATE, turn_on
        else:
            off = all(manager in off_by_default() for manager in managers)
            yield RENOVATE, "add a Renovate configuration (renovate.json)" + (f" and {turn_on}" if off else "")
    if can.get(SCALA_STEWARD):
        yield SCALA_STEWARD, "run Scala Steward"
    if can.get(PRE_COMMIT_CI):
        yield PRE_COMMIT_CI, "run pre-commit.ci, whose autoupdate updates the hooks"


def _hint(subject: str, directories: tuple[str, ...], found: Configured) -> str:
    """How to update `subject`: with the project's configured updaters if any can, else any that can."""
    ways = list(_ways(subject, directories, found))
    configured_ = [how for updater, how in ways if found.configures(updater)]
    return "; or ".join(configured_ or [how for _, how in ways])


def _not_updated(message: str, missing: tuple[Updatable, ...], found: Configured) -> Result:
    """Fail that `missing` is not updated, with how to update each subject."""
    if not found.updaters:
        message = NOTHING + (f": {', '.join(found.empty)} updates nothing" if found.empty else "")
    nothing = (Detail.about(_UPDATES_NOTHING.format(path=path), (path,)) for path in found.empty)
    subjects = dict.fromkeys(updatable.subject for updatable in missing)
    hints = (
        _hint(subject, tuple(dict.fromkeys(item.directory for item in missing if item.subject == subject)), found)
        for subject in subjects
    )
    return Result.failed(message, *nothing, *hints, *found.files())


_COOLDOWN_HINT = (
    "wait before adopting a release, so a compromised one can be caught first: Dependabot `cooldown` "
    "(default-days), Renovate `minimumReleaseAge`"
)


def _updated(found: tuple[Updatable, ...], configured: Configured, what: str) -> Result:
    by = both(dict.fromkeys(name for updatable in found for name in updatable.by))
    hasty = tuple(
        dict.fromkeys(why for item in found for why in configured.without_cooldown(item.subject, item.directory))
    )
    if hasty:
        warned = Result.warned(
            f"{what} updated by {by}, but releases are adopted at once", *hasty, _COOLDOWN_HINT, cause="core-only"
        )
        # Each manifest its own item (#939): one updated without a cooldown is core-only.
        lines = itemized(
            ("core-only",) if configured.without_cooldown(item.subject, item.directory) else () for item in found
        )
        return replace(warned, lines=lines)
    return Result.passed(f"{what} updated by {by}", *configured.files())


def _judged(found: tuple[Updatable, ...], configured: Configured, what: str, *, named: bool) -> Result:
    """Fail where `what` is not updated (naming managers when `named`); else pass."""
    if missing := tuple(updatable for updatable in found if not updatable.by):
        paths = ", ".join(path for updatable in missing for path in updatable.paths)
        managers = f" ({both(dict.fromkeys(updatable.subject for updatable in missing))})" if named else ""
        failed = _not_updated(f"the {what} in {paths}{managers} are not updated", missing, configured)
        # Each manifest its own item (#939): one nothing updates is absent, as code no run reaches is (ground-truth
        # rule, 2026-12-08).
        lines = itemized(("absent",) if not item.by else () for item in found)
        return replace(failed, lines=lines)
    return _updated(found, configured, f"the {what} are")


def judge_updates(answer: UpdatesAnswer, *, allow_unknown: bool) -> Result:
    """Pass when every updatable manifest is updated; else fail. Skip a unit with nothing updatable."""
    if not answer.declared:
        return Result.skipped("no dependencies are declared, so there are none to update")
    settled = skipped_or_unknown(
        answer.answer,
        answer.configured.unknowns,
        impossible=f"no updater can update the dependencies ({both(answer.declared)})",
        asks="whether the dependencies are updated",
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    return _judged(answer.found, answer.configured, "dependencies", named=True)


def judge_reused(answer: ReusedAnswer, *, allow_unknown: bool) -> Result:
    """Pass when references of one kind are updated wherever they are read from; else warn."""
    settled = skipped_or_unknown(
        answer.answer,
        answer.configured.unknowns,
        impossible="",
        asks=f"whether the {answer.language} references are updated",
        allow_unknown=allow_unknown,
    )
    if settled is not None:
        return settled
    return _judged(answer.found, answer.configured, "references", named=False)


__all__ = ["NOTHING", "judge_reused", "judge_updates"]
