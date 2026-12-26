"""Every CI configuration is in use: a leftover from an abandoned CI misleads readers about what is tested."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import replace

from project_validator.ci.defunct import Defunct
from project_validator.core import Context, Result, repository_check
from project_validator.policy import both, unknown
from project_validator.words import counted

REMOVE_HINT = (
    "remove a CI configuration the project no longer runs, or bring it back to life: "
    "one that does not run misleads its readers about what is tested"
)
BADGE_HINT = "remove a badge of a service that shut down: it shows nothing of the project"
HISTORY_NOTE = (
    "neither the git history nor the file dates (alike in a fresh or shallow clone) tell when each CI configuration "
    "last changed, so their ages are not compared"
)


@repository_check(
    name="ci-current",
    description="Every CI configuration is in use, none left from a CI the project moved away from",
)
def ci_current(context: Context) -> Result:
    found = context.ci_currency
    if not context.ci_files and not found.defunct:
        return Result.skipped("no CI configuration")
    note = (HISTORY_NOTE,) if found.undated else ()
    reasons = tuple(reason for defunct in found.defunct for reason in (*defunct.certain, *defunct.history))
    if certain := [defunct for defunct in found.defunct if defunct.certain]:
        failed = Result.failed("; ".join(_said(certain)), *reasons, *_hints(certain), *note)
        return replace(failed, floor=_in_use(context, certain))
    unsettled = tuple(found.reason for found in found.unsettled)
    if unsettled and not context.options.allow_unknown:
        # Judged as live everywhere else; only this check (and ci-present, when it is the only CI) errs, and the
        # ledger books it on its own (docs/rules.md section 6).
        return unproven(context)
    note = (*unsettled, *note)
    if found.defunct:
        return replace(_left_behind(found.defunct, reasons), floor=_in_use(context, found.defunct))
    return Result.passed("no CI configuration is known to be defunct", *note)


def unproven(context: Context) -> Result:
    """UNKNOWN: whether the outside CI services nothing in the repository shows running run, saying why of each."""
    names = [found.provider for found in context.ci_currency.unsettled]
    providers = f"{both(names)} {'run' if len(names) > 1 else 'runs'}"
    reasons = (found.reason for found in context.ci_currency.unsettled)
    found = unknown(f"whether {providers}", (), *reasons, because="nothing in the repository shows it")
    return replace(found, causes=("unproven",))


def _in_use(context: Context, defunct: Collection[Defunct]) -> float:
    """The share of the CI configurations (and services shown by a badge) that are not `defunct`: it fills (#933)."""
    every = {found.provider for found in context.ci_currency.defunct} | {ci.provider.name for ci in context.ci_files}
    return (len(every) - len(defunct)) / len(every)


def _left_behind(defunct: Iterable[Defunct], reasons: tuple[str, ...]) -> Result:
    """Configurations only their history shows fell years behind the CI that runs: say that, not what the project
    intends."""
    names = [found.provider for found in defunct]
    one = len(names) == 1
    message = f"{both(names)} {'is' if one else 'are'} not shown to run here, so {'it' if one else 'they'} can"
    return Result.warned(f"{message} break unnoticed", *reasons, REMOVE_HINT, cause="found")


def _said(certain: list[Defunct]) -> Iterator[str]:
    """What is certainly defunct: the configurations, then the badges of services that left no file."""
    configurations = [found.provider for found in certain if found.paths]
    badges = [found.provider for found in certain if not found.paths]
    if configurations:
        be = "is" if len(configurations) == 1 else "are"
        yield f"{counted(len(configurations), 'CI configuration')} {be} defunct: {', '.join(configurations)}"
    if badges:
        of = "is of a service" if len(badges) == 1 else "are of services"
        yield f"{counted(len(badges), 'README badge')} {of} that shut down: {', '.join(badges)}"


def _hints(certain: list[Defunct]) -> Iterator[str]:
    """What to do about each kind of `certain`."""
    if any(found.paths for found in certain):
        yield REMOVE_HINT
    if not all(found.paths for found in certain):
        yield BADGE_HINT
