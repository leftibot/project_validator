"""When a job runs, by the filters that narrow its provider's triggers (rules §5): before merge (a pull request, or a
push to the change's branch), only after it (a push to a named branch, a tag, a schedule), or only by hand."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from itertools import product

from project_validator.facts.exit_status import AFTER_MERGE, BY_HAND

# Branch names that are the default or a release line: a push only to them runs after merge.
_MERGED_BRANCH = re.compile(
    r"^(main|master|trunk|develop|development|dev|stable|next|default|gh-pages|"
    r"(release|releases|rel|support|maint|maintenance|hotfix|v?\d)[\w./*-]*)$"
)
# What makes an entry of a branch filter a pattern. An entry with none names one branch.
_BRANCH_PATTERN = re.compile(r"[*?+\[]")


def one_branch(name: str) -> bool:
    """Whether a branch filter's entry takes no work branches: a default or release branch, or one branch by name."""
    return bool(_MERGED_BRANCH.match(name)) or not _BRANCH_PATTERN.search(name)


# Regex syntax: a branch pattern with any may take a work branch.
_REGEX_SYNTAX = re.compile(r"[\\.*+?()\[\]{}|^$]")


def regex_takes_work_branch(pattern: str, *, whole: bool = False) -> bool:
    """Whether a branch `/regex/` may take a work branch: none that names default or release branches (`main`,
    `release-.*`); else any with regex syntax, or a plain name it may find inside a longer one (unless `whole`, or
    anchored `^…$`)."""
    body = pattern.removeprefix("^").removesuffix("$")
    exact = whole or (pattern.startswith("^") and pattern.endswith("$"))
    return not _MERGED_BRANCH.match(body) and (bool(_REGEX_SYNTAX.search(body)) or not exact)


# The branches a run is on whose names are not known: a named branch (`NAMED`: the default, or a release line) is
# "main" or any name the job's conditions give (`branch = master`); the change's branch (`WORK`) is "a-change" or any
# name they give that is no named branch's (`branch =~ ^feature`). A condition holds in the run if it holds for one.
NAMED, WORK = "\0named", "\0work"
_WORD = re.compile(r"[\w./-]+")


def for_some_name(text: str, run: Mapping[str, str], holds: Callable[[dict[str, str]], bool | None]) -> bool | None:
    """Whether `holds` of `run` with its unnamed branches given each name `text` allows them: True for one, else None
    for one, else False."""
    words = _WORD.findall(text)
    choices = {NAMED: ("main", *words), WORK: ("a-change", *(word for word in words if not _MERGED_BRANCH.match(word)))}
    marks = [mark for mark in choices if mark in run.values()]
    found = set()
    for names in product(*(choices[mark] for mark in marks)):
        if len(set(names)) < len(names):
            continue  # the change's branch is no named branch
        given = dict(zip(marks, names, strict=True))  # pragma: no mutate (`product` gives one name per mark)
        found.add(holds({key: given.get(value, value) for key, value in run.items()}))
    return True if True in found else None if None in found else False


def named_branches(names: Iterable[str]) -> bool:
    """Whether a list of branches to run on takes no work branch (upstream #765): a change on another never runs."""
    listed = list(names)
    return bool(listed) and all(map(one_branch, listed))


def timing(before: Iterable[bool | None], after: Iterable[tuple[str, bool | None]]) -> str:
    """Why a job runs only after merge or by hand, else "": whether each run before merge runs it, then each named run
    after merge, in order; None (not known) counts as running it."""
    if any(runs is not False for runs in before):
        return ""
    for name, runs in after:
        if runs is not False:
            return f"{AFTER_MERGE} (on: {name})"
    return BY_HAND


def requirement(before: Iterable[bool | None], written: str) -> str:
    """`written`, when no run before merge certainly runs the job but whether one does is not known: before merge, the
    job requires it (rules §5: only "before merge" is UNKNOWN); else ""."""
    found = set(before)
    return written if None in found and True not in found else ""


__all__ = [
    "NAMED",
    "WORK",
    "for_some_name",
    "named_branches",
    "one_branch",
    "regex_takes_work_branch",
    "requirement",
    "timing",
]
