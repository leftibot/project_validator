from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.checks.ci_current import unproven
from project_validator.ci import CiFile
from project_validator.ci.local_checks import entry_command
from project_validator.core import Context, Detail, Result, Status, repository_check
from project_validator.facts import HIDES_NO_GATE, ActionStep, Command, Facts, Unknown
from project_validator.facts.exit_status import AFTER_MERGE, BY_HAND
from project_validator.policy import lifted
from project_validator.questions import unread

_PLACEHOLDER = policy_tables.load("placeholders")["ci"]
# Steps that build, test and check nothing: CI of only these is a placeholder (upstream #480, #584).
_DO_NOTHING = frozenset(policy_tables.load("inert_commands")["programs_that_do_nothing"]) | frozenset(
    _PLACEHOLDER["programs"]
)
ADD_CI = "add a CI configuration that builds the project and runs its tests and checks on every change"


def does_nothing(step: str, words: tuple[str, ...] = ()) -> bool:
    """Whether a step builds, tests and checks nothing: a do-nothing program, a version query (`python --version`),
    or a checkout or setup action."""
    if "/" in step:
        return step in _PLACEHOLDER["actions"] or any(fnmatchcase(step, glob) for glob in _PLACEHOLDER["action_globs"])
    return step in _DO_NOTHING or (len(words) == 1 and words[0] in _PLACEHOLDER["version_queries"])


def _when(advisory: str) -> str:
    """Why a step runs only by hand or only after merge, one of the reasons of its `advisory`, else "": it runs before
    merge."""
    for part in advisory.split("; "):
        if part.startswith((BY_HAND, AFTER_MERGE)):
            return part
    return ""


def _in_live(paths: set[str], path: str, job: str) -> bool:
    """Whether a fact of `path` in `job` is the live CI's: a GitHub Actions job is named after its workflow, also for
    the steps of an action or of a workflow it calls, here or in another repository (`remote`); other providers' jobs
    are their file's."""
    return path in paths or job.partition(":")[0] in paths


def _steps(
    context: Context, live: tuple[CiFile, ...]
) -> tuple[list[tuple[str, bool, str]], tuple[str, ...], list[str]]:
    """Each step the live CI runs, by program or action, with whether it does nothing and why it runs only by hand or
    after merge ("" when before merge); what of it was not read; and when each command whose program is not read
    runs, as its job does (#917)."""
    paths = {ci_file.path for ci_file in live}
    facts = context.facts
    ran = [found for found in facts.of(Command) if _in_live(paths, found.origin.path, found.job)]
    # A program that is an expression not read (`${{ inputs.command }}`) is no known step.
    known = [command for command in ran if "$" not in command.argv[0]]
    commands = [
        (name, does_nothing(name, command.argv[1:]), _when(command.advisory))
        for command in known
        for name in (PurePosixPath(command.argv[0]).name,)
    ]
    unread_runs = [_when(command.advisory) for command in ran if "$" in command.argv[0]]
    actions = [
        (step.uses.partition("@")[0].lower(), _when(step.advisory))
        for step in facts.of(ActionStep)
        if step.job.partition(":")[0] in paths
    ]
    steps = commands + [(action, does_nothing(action), when) for action, when in actions]
    return steps, _hidden(facts, paths), unread_runs


def _hidden(facts: Facts, paths: set[str]) -> tuple[str, ...]:
    """What of the live CI's jobs or commands was not read."""
    return tuple(
        unread(found)
        for found in facts.of(Unknown)
        if _in_live(paths, found.origin.path, found.job) and found.hides in ("jobs", "commands", HIDES_NO_GATE)
    )


def _no_live_ci(context: Context) -> Result:
    """Why there is no CI: no configuration, or only defunct ones."""
    if not context.ci_files:
        # A provider with no configuration file (OCaml-CI) is not looked for.
        searched = ", ".join(provider.name for provider in context.providers if provider.files or provider.directories)
        return Result.failed(f"no CI configuration found (looked for {searched})", ADD_CI)
    # A CI that no longer runs is no CI; ci-current says why each is defunct.
    defunct = "; ".join(found.where() for found in context.ci_currency.configurations)
    return Result.failed(f"only defunct CI configuration found: {defunct}; see ci-current", ADD_CI)


@repository_check(name="ci-present", description="The project has continuous integration configured")
def ci_present(context: Context) -> Result:
    if context.local_pipeline:
        commands = ", ".join(entry_command(ci_file.path) for ci_file in context.ci_files)
        return Result.failed(
            f"no CI configuration; the local checks ({commands}) run only by hand",
            "run the same checks in CI (GitHub Actions, GitLab CI, ...) on every change",
            cause="by-hand",
        )
    live = context.live_ci_files
    if not live:
        return _no_live_ci(context)
    providers = ", ".join(dict.fromkeys(ci_file.provider.name for ci_file in live))
    paths = (Detail.whole(ci_file.path) for ci_file in live)
    steps, unread_steps, unread_runs = _steps(context, live)
    if all(nothing for _step, nothing, _when in steps):
        only = f", only {', '.join(sorted({step for step, _nothing, _when in steps}))}" if steps else ""
        placeholder = Result.failed(
            f"the CI ({providers}) runs no build, test or check step{only}: a placeholder is no CI", *paths
        )
        # A step not read may be one (docs/rules.md section 1, rule 2).
        asks = f"whether the CI ({providers}) runs a build, test or check step"
        return lifted(placeholder, unread_steps, asks, allow_unknown=context.options.allow_unknown)
    timings = [when for _step, nothing, when in steps if not nothing] + unread_runs
    return _timed(context, live, _proven(context, live, providers, tuple(paths)), timings, providers)


def _timed(context: Context, live: tuple[CiFile, ...], found: Result, timings: list[str], providers: str) -> Result:
    """`found`, unless every step that does something (`timings`, when each runs) runs only after merge or by hand
    (`_late`)."""
    if found.status is not Status.PASS or not all(timings):
        return found
    # A command not read runs when its job does; only jobs not read may run before merge.
    paths_of = {ci_file.path for ci_file in live}
    jobs = tuple(
        unread(found) for found in context.facts.of(Unknown) if found.hides == "jobs" and found.origin.path in paths_of
    )
    asks = f"whether the CI ({providers}) runs before merge"
    return lifted(_late(found, timings), jobs, asks, allow_unknown=context.options.allow_unknown)


def _late(found: Result, timings: list[str]) -> Result:
    """CI whose every step runs only after merge warns; only by hand, fails (docs/rules.md section 5, #917)."""
    hint = "run CI on every pull request or push"
    for when in timings:
        if when.startswith(AFTER_MERGE):
            return Result.warned(f"{found.message}, but {when}", *found.details, hint, cause="after-merge")
    return Result.failed(f"{found.message}, but {timings[0]}", *found.details, hint, cause="by-hand")


def _proven(context: Context, live: tuple[CiFile, ...], providers: str, paths: Iterable[Detail]) -> Result:
    """PASS, unless every live configuration is of an outside service nothing shows running: UNKNOWN, naming it and
    the proof it needs; with `--allow-unknown`, PASS saying so (docs/rules.md section 6, #887)."""
    unsettled = {found.provider: found.reason for found in context.ci_currency.unsettled}
    if any(ci_file.provider.name not in unsettled for ci_file in live):
        return Result.passed(f"CI configuration found for {providers}", *paths)
    if context.options.allow_unknown:
        return Result.passed(f"CI configuration found for {providers}", *paths, *unsettled.values())
    return unproven(context)
