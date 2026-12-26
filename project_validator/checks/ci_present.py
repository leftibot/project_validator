from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.checks.ci_current import unproven
from project_validator.ci import CiFile
from project_validator.ci.local_checks import entry_command
from project_validator.core import Context, Detail, Result, repository_check
from project_validator.facts import ActionStep, Command, Unknown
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


def _steps(context: Context, live: tuple[CiFile, ...]) -> tuple[list[tuple[str, bool]], tuple[str, ...]]:
    """Each step the live CI runs, by program or action, with whether it does nothing; and what of it was not read."""
    paths = {ci_file.path for ci_file in live}

    def in_live(path: str, job: str) -> bool:
        # A GitHub Actions job is named after its workflow, also for the steps of an action or of a workflow it calls,
        # here or in another repository (`remote`); other providers' jobs are their file's.
        return path in paths or job.partition(":")[0] in paths

    facts = context.facts
    hidden = [
        found
        for found in facts.of(Unknown)
        if in_live(found.origin.path, found.job) and found.hides in ("jobs", "commands")
    ]
    commands = [
        (name, does_nothing(name, command.argv[1:]))
        for command in facts.of(Command)
        # A program that is an expression not read (`${{ inputs.command }}`) is no known step.
        if command.argv and "$" not in command.argv[0] and in_live(command.origin.path, command.job)
        for name in (PurePosixPath(command.argv[0]).name,)
    ]
    actions = (
        step.uses.partition("@")[0].lower() for step in facts.of(ActionStep) if step.job.partition(":")[0] in paths
    )
    return commands + [(action, does_nothing(action)) for action in actions], tuple(map(unread, hidden))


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
    steps, unread_steps = _steps(context, live)
    if all(nothing for _step, nothing in steps):
        only = f", only {', '.join(sorted({step for step, _nothing in steps}))}" if steps else ""
        placeholder = Result.failed(
            f"the CI ({providers}) runs no build, test or check step{only}: a placeholder is no CI", *paths
        )
        # A step not read may be one (docs/rules.md section 1, rule 2).
        asks = f"whether the CI ({providers}) runs a build, test or check step"
        return lifted(placeholder, unread_steps, asks, allow_unknown=context.options.allow_unknown)
    return _proven(context, live, providers, paths)


def _proven(context: Context, live: tuple[CiFile, ...], providers: str, paths: Iterable[Detail]) -> Result:
    """PASS, unless every live configuration is of an outside service nothing shows running: UNKNOWN, naming it and
    the proof it needs; with `--allow-unknown`, PASS saying so (docs/rules.md section 6, #887)."""
    unsettled = {found.provider: found.reason for found in context.ci_currency.unsettled}
    if any(ci_file.provider.name not in unsettled for ci_file in live):
        return Result.passed(f"CI configuration found for {providers}", *paths)
    if context.options.allow_unknown:
        return Result.passed(f"CI configuration found for {providers}", *paths, *unsettled.values())
    return unproven(context)
