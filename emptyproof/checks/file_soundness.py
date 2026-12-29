"""CI or pre-commit checks the binary and asset files (upstream #383, part B): ClamAV or YARA for every kind, or a
tool that decodes its kind. A project with no such files skips the check."""

from __future__ import annotations

from emptyproof.core import Context, Result, repository_check
from emptyproof.judging import not_enforced
from emptyproof.policy.file_soundness import judge_file_soundness
from emptyproof.questions.file_soundness import file_soundness_answer


@repository_check(
    name="file-soundness", description="CI checks the project's binary and asset files (e.g. ClamAV, magick, qpdf)"
)
def file_soundness(context: Context) -> Result:
    answer = file_soundness_answer(context.facts)
    return not_enforced(judge_file_soundness(answer, allow_unknown=context.options.allow_unknown), answer)
