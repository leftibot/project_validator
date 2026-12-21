"""Build output policies: every version control system in use ignores the build outputs, and none is committed."""

from __future__ import annotations

from dataclasses import replace

from project_validator.core import Result
from project_validator.policy.docker_ignore import docker_ignore_result
from project_validator.questions import Answer
from project_validator.questions.docker_ignore import DockerIgnoreAnswer
from project_validator.questions.outputs import CommittedAnswer, IgnoreAnswer

# How many committed outputs to list.
LISTED = 5
COMMITTED_HINT = "remove them from version control (git rm -r --cached <path>) and ignore them"


def _skipped(language: str) -> Result:
    return Result.skipped(f"no known build output of {language}")


def judge_ignored(answer: IgnoreAnswer | DockerIgnoreAnswer, *, allow_unknown: bool) -> Result:
    """Pass when every ignore file ignores every build output; warn, with a hint, for each one not ignored.

    Dockerfiles are judged on their build contexts' .dockerignore files."""
    del allow_unknown  # ignore files and build contexts are read, never unknown
    if isinstance(answer, DockerIgnoreAnswer):
        return docker_ignore_result(answer)
    if answer.answer is Answer.IMPOSSIBLE:
        return _skipped(answer.language)
    missing = [output for output in answer.outputs if output.unignored()]
    if missing:
        messages = (
            f"{', '.join(files)} {'does' if len(files) == 1 else 'do'} not ignore {output.name}"
            for output in missing
            if (files := output.unignored())
        )
        return Result.warned(
            "; ".join(dict.fromkeys(messages)), *dict.fromkeys(output.hint for output in missing), cause="core-only"
        )
    found = (f"{path} ignores {entry}" for output in answer.outputs for path, entry in output.entries)
    return Result.passed("; ".join(dict.fromkeys(found)))


def judge_committed(answer: CommittedAnswer, *, allow_unknown: bool) -> Result:
    """Fail when a build output is committed, listing the first few."""
    if answer.answer is Answer.IMPOSSIBLE:
        return _skipped(answer.language)
    if not (count := len(answer.committed)):
        return Result.passed("no build outputs are committed")
    found = Result.failed(
        f"{count} build output{'s are' if count != 1 else ' is'} committed",
        *answer.committed[:LISTED],
        *((f"and {count - LISTED} more",) if count > LISTED else ()),
        COMMITTED_HINT,
    )
    # The share of the tracked files that are no output fills (#933).
    return replace(found, floor=(answer.tracked - answer.inside) / answer.tracked)


__all__ = ["COMMITTED_HINT", "judge_committed", "judge_ignored"]
