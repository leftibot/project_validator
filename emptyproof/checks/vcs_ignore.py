"""An ignore file keeps build outputs out of version control."""

from __future__ import annotations

from dataclasses import replace

from emptyproof.checks.committed_artifacts import output_languages
from emptyproof.core import Check, Context, Result
from emptyproof.facts import Facts
from emptyproof.facts.structure import project_formats, project_languages
from emptyproof.judging import answered_check
from emptyproof.policy.outputs import judge_ignored
from emptyproof.questions import LanguageAnswers
from emptyproof.questions.docker_ignore import DOCKERFILE, DockerIgnoreAnswer, docker_ignore_answers
from emptyproof.questions.outputs import IgnoreAnswer, empty_ignore_files, ignore_files, ignored_outputs
from emptyproof.tools.version_control import IGNORE_FILES

IGNORE_FILE_NAMES = ", ".join(IGNORE_FILES)


def _needing_an_ignore_file(ignored: Check) -> Check:
    """`ignored`, but failing when there is no ignore file with patterns, unless Dockerfiles are all it judges: their
    builds write nothing into the tree."""

    def run(context: Context) -> Result:
        facts = context.facts
        present = project_languages(facts) | project_formats(facts)
        if ignore_files(facts) or (DOCKERFILE in present and not present & output_languages()):
            return ignored.run(context)
        if empty := empty_ignore_files(context.facts):
            holds = "holds" if len(empty) == 1 else "hold"
            missing = f"{', '.join(empty)} {holds} no patterns, only comments and blank lines, so it ignores nothing"
        else:
            missing = f"no version control ignore file found ({IGNORE_FILE_NAMES})"
        return Result.failed(
            f"{missing}; build outputs can be committed by accident",
            "consider adding a .gitignore (or your version control system's equivalent) that ignores build outputs",
        )

    return replace(ignored, run=run)


def _answers(language: str, facts: Facts) -> LanguageAnswers[IgnoreAnswer | DockerIgnoreAnswer]:
    """Docker's build contexts for Dockerfiles; build outputs otherwise."""
    return docker_ignore_answers(language, facts) if language == DOCKERFILE else ignored_outputs(language, facts)


vcs_ignore = _needing_an_ignore_file(
    answered_check(
        name="vcs-ignore",
        description="A .gitignore (or .hgignore, .bzrignore, ...) keeps build outputs (e.g. build/, __pycache__/, "
        "target/) out of version control; a .dockerignore keeps them out of an image's build context",
        languages=lambda: output_languages() | {DOCKERFILE},
        answers=_answers,
        judge=judge_ignored,
    )
)
