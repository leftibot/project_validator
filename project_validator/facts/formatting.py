"""Formatting as a tool aspect: whether a run enforces the project's formatting.

A run checks (`ruff format --check`) or applies (`black .`). Applying also enforces when the changes fail the job or
land in the change: a pre-commit hook, `git diff --exit-code`, or a commit pushed back (docs/rules.md, "Fix mode").
"""

from __future__ import annotations

import enum
import math
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from project_validator import policy_tables
from project_validator.facts import ActionStep, CiTriggers, Command, Facts, Setting, resolved
from project_validator.facts.arguments import has_option, positional, program, starts_with
from project_validator.facts.exit_status import AFTER_MERGE, ON_LABEL
from project_validator.facts.expansion import action_repository, from_hook
from project_validator.facts.tools import Claim, Definition, Run, Tool, provided

FORMAT = "format"


class Enforcement(enum.StrEnum):
    """`check`: the run fails when a file is not formatted. `apply`: it rewrites the files."""

    CHECK = "check"
    APPLY = "apply"


def format_tool(
    *,
    name: str,
    languages: frozenset[str],
    can: Mapping[Enforcement, str],
    formats: Claim,
    style: Definition,
    reads: tuple[str, ...] = (),
) -> Tool:
    """A formatter: `can` maps each enforcement to how to ask for it; `style` is where the project defines its
    formatting, and whether there is a default."""
    return Tool(
        name=name,
        languages=languages,
        can={FORMAT: {str(level): how for level, how in can.items()}},
        claims=formats,
        reads=reads,
        definitions={FORMAT: style},
    )


def _keeps(command: Command) -> bool | None:
    """True if `command` fails on changes (`git diff --exit-code`); False if it only shows them (`git diff`,
    `git status --porcelain`, a tested `git diff --quiet`); None otherwise. A commit is judged with its push (see
    `_pushes`)."""
    argv = resolved(command)
    if program(argv) != "git" or len(argv) < 2:
        return None
    if argv[1] == "diff" and has_option(argv, "--exit-code", "--quiet") and _can_fail(command.advisory):
        return True
    return False if argv[1] == "diff" or (argv[1] == "status" and has_option(argv, "--porcelain", "-s")) else None


def _can_fail(why: str) -> bool:
    """Whether a step with the advisory reason `why` fails its job; that the job runs late is judged with the run."""
    return not why or why.startswith((AFTER_MERGE, ON_LABEL))


# An earlier step's output used in a later step's condition (`if: steps.diff.outputs.has_diff == 'true'`).
_STEP_OUTPUT = re.compile(r"\bsteps\.[\w-]+\.outputs\.")


def _fails_on_a_step(facts: Facts, job: str) -> bool:
    """Whether a step fails the job (`exit 1`, `false`) conditioned on an earlier step's output, such as a diff."""
    for command in facts.where(Command, job=job):
        argv = resolved(command)
        fails = argv[:1] == ("false",) or (argv[:1] == ("exit",) and argv[1:2] not in ((), ("0",)))
        if fails and command.condition and _STEP_OUTPUT.search(command.condition):
            return True
    return False


# Steps that commit a job's fixes back (policy/fix_commits.toml).
_COMMITS = policy_tables.load("fix_commits")
# The major version of a `uses:` given as a version tag; a commit or a branch is read as the newest version.
_MAJOR = re.compile(r"@v(\d+)(?:\.\d+)*$")
NO_BRANCH = "on a pull request {} has no branch to push to"


def _on_no_branch(job: str, facts: Facts) -> bool:
    """Whether the job's checkout is of no branch: it runs on pull requests, no push to the change's own branch runs
    it, and its checkout names no `ref:`. What another `ref:` checks out is not judged."""
    workflow = job.partition(":")[0]
    pulled = any(
        found.origin.path == workflow and "pull_request" in found.events and not found.any_branch
        for found in facts.of(CiTriggers)
    )
    named = any(
        action_repository(step.uses) == "actions/checkout" and step.inputs.get("ref")
        for step in facts.where(ActionStep, job=job)
    )
    return pulled and not named


def _picks_branch(step: ActionStep, entry: Mapping[str, Any]) -> bool:
    """Whether a commit action pushes to a branch it knows: an input names one, or its version pushes to the pull
    request's branch by itself."""
    if any(step.inputs.get(name) for name in entry["branch_inputs"]):
        return True
    picks: Mapping[str, int] = entry["picks_branch"]
    if (found := _MAJOR.search(step.uses)) is None:
        return "before" not in picks
    return picks["from"] <= int(found[1]) < picks.get("before", math.inf)


def _names_branch(push: Command) -> bool:
    """Whether a `git push` says what to push, beyond the remote and `HEAD`."""
    words, _ = positional(resolved(push)[1:])
    return any(word != "HEAD" for word in words[1:])


def _pushed(by: str, why: str, *, lands: bool) -> tuple[bool, str]:
    """Whether a push by `by` counts, and why the fix does not land where it does not: a push that cannot work counts
    by failing the job, unless `why` says the step cannot fail."""
    if lands:
        return True, ""
    stranded = NO_BRANCH.format(by)
    if _can_fail(why):
        return True, f"{stranded}, so its failed push is what fails the job"
    return False, f"{stranded}, and it cannot fail the job ({why})"


def _pushes(job: str, facts: Facts) -> Iterator[tuple[bool, str]]:
    """Each step of the job that is there to commit its fixes: whether it counts, and why the fixes do not land in the
    change ("" where they do)."""
    stranded = _on_no_branch(job, facts)
    steps = [(step, action_repository(step.uses)) for step in facts.where(ActionStep, job=job)]
    for step, name in steps:
        if name in _COMMITS["separate_pull_requests"]:
            yield False, f"{step.uses} opens a separate pull request"
        elif name in _COMMITS["landing_actions"]:
            yield True, ""
        elif (entry := _COMMITS["actions"].get(name)) is not None:
            yield _pushed(step.uses, step.advisory, lands=not stranded or _picks_branch(step, entry))
    pushed = any(name in _COMMITS["push_actions"] for _, name in steps)
    yield from _committed(facts.where(Command, job=job), stranded=stranded, pushed=pushed)


def _committed(commands: Iterable[Command], *, stranded: bool, pushed: bool) -> Iterator[tuple[bool, str]]:
    """The same for a job's `git commit`: judged by each `git push` beside it, else by whether an action pushes it."""
    found = [(command, resolved(command)) for command in commands]
    if not any(starts_with(argv, ("git", "commit")) for _, argv in found):
        return
    pushes = [command for command, argv in found if starts_with(argv, ("git", "push"))]
    for push in pushes:
        yield _pushed("`git push`", push.advisory, lands=not stranded or _names_branch(push))
    if not pushes:
        yield pushed, "" if pushed else "the job runs `git commit` but no `git push`"


@dataclass(frozen=True, slots=True)
class Kept:
    """What becomes of the changes a command makes: whether they fail CI or are committed (`enforced`: False when the
    job only shows the diff, None when nothing looks at them), and why they do not land in the change where a step is
    there to commit them (`unlanded`)."""

    enforced: bool | None
    unlanded: str = ""


def changes_kept(command: Command, facts: Facts) -> Kept:
    """What becomes of `command`'s changes: enforced by a pre-commit hook, or by a job that fails on the diff
    (upstream #285) or pushes a commit of them (upstream #728)."""
    if from_hook(command):
        return Kept(enforced=True)
    shown = [found for other in facts.where(Command, job=command.job) if (found := _keeps(other)) is not None]
    if any(shown):
        return Kept(enforced=True)
    pushes = list(_pushes(command.job, facts))
    if counted := [why for counts, why in pushes if counts]:
        return Kept(enforced=True, unlanded="" if "" in counted else counted[0])
    enforced = _fails_on_a_step(facts, command.job) if shown else None
    return Kept(enforced=enforced, unlanded="" if enforced or not pushes else pushes[0][1])


def formatted(
    command: Command,
    facts: Facts,
    *,
    checks: bool,
    applies: bool = True,
    read: Iterable[Setting | str] = (),
    heuristic: bool = False,
) -> Run | None:
    """A formatter run, enforcing when it `checks`, or `applies` with enforced changes (see `changes_kept`). A run that
    does neither (only prints) is None."""
    if not (checks or applies or from_hook(command)):
        return None
    kept = Kept(enforced=None) if checks else changes_kept(command, facts)
    level = Enforcement.CHECK if checks or kept.enforced else Enforcement.APPLY
    return replace(provided(FORMAT, level, read=read, heuristic=heuristic), unlanded=kept.unlanded)


def _given(argv: tuple[str, ...], words: frozenset[str]) -> bool:
    return any(has_option(argv, word) if word.startswith("-") else word in argv[1:] for word in words)


def flagged(
    *prefixes: tuple[str, ...],
    checks: Iterable[str] | None = None,
    applies: Iterable[str] | None = None,
    reports: Iterable[str] = (),
) -> Claim:
    """Claim formatter runs by commands starting with one of `prefixes` (`("ruff", "format")`).

    It checks when a `checks` word is given and applies when an `applies` word is; None for either means "when not
    the other". A `reports` word (`black --diff`) only prints the changes: without a `checks` word, the run neither
    checks nor applies. Words starting with `-` are options; others may appear anywhere after the prefix.
    """
    checking = None if checks is None else frozenset(checks)
    applying = None if applies is None else frozenset(applies)
    reporting = frozenset(reports)

    def claims(command: Command, facts: Facts) -> Run | None:
        argv = resolved(command)
        if starts_with(argv, *prefixes) is None:
            return None
        applied = applying is not None and _given(argv, applying)
        checked = not applied if checking is None else _given(argv, checking)
        unless = checked or _given(argv, reporting)
        return formatted(command, facts, checks=checked, applies=applied if applying is not None else not unless)

    return claims


__all__ = ["FORMAT", "NO_BRANCH", "Enforcement", "Kept", "changes_kept", "flagged", "format_tool", "formatted"]
