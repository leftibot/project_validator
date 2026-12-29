"""File soundness policy: a tool CI runs checks each kind of binary and asset file the project holds."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import unknown
from emptyproof.questions import Answer
from emptyproof.questions.file_soundness import FileSoundnessAnswer

HINT = (
    "run ClamAV (clamscan -r .) over the repository, or a tool that decodes each kind of file (magick identify "
    "-regard-warnings, pngcheck, qpdf --check, fontbakery, ffprobe -v error, gltf_validator)"
)
# How many unchecked files of a kind are named.
LISTED = 3


def _named(files: tuple[str, ...]) -> str:
    return ", ".join(files[:LISTED]) + (f" and {len(files) - LISTED} more" if len(files) > LISTED else "")


def judge_file_soundness(answer: FileSoundnessAnswer, *, allow_unknown: bool) -> Result:
    """Pass when every kind is checked; fail naming each kind no tool checks; skip without such files. Unknown when an
    unread command may check a kind."""
    if answer.answer is Answer.IMPOSSIBLE:
        return Result.skipped("the project holds no binary or asset files (images, PDFs, fonts, media, archives)")
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown("whether CI checks the binary files", answer.unknowns, HINT)
    if unchecked := answer.unchecked():
        message = "; ".join(f"no tool checks the {kind} files ({_named(answer.files[kind])})" for kind in unchecked)
        return Result.failed(message, HINT)
    return Result.passed(f"CI checks the binary files with {', '.join(answer.tools())}")


__all__ = ["HINT", "judge_file_soundness"]
