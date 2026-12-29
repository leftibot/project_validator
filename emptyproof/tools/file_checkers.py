"""Tools that check binary and asset files (upstream #383, part B): ClamAV and YARA for every kind, and tools that
decode one kind (`policy/file_soundness.toml`). Each provides `SOUNDNESS` at the kinds it checks."""

from __future__ import annotations

from collections.abc import Mapping

from emptyproof import policy_tables
from emptyproof.facts.tools import Condition, Run, Tool, all_of, any_of, provided, starts, when, with_option

SOUNDNESS = "file-soundness"
# Each kind, by the suffixes of its files.
KINDS: Mapping[str, tuple[str, ...]] = {
    kind: tuple(suffixes) for kind, suffixes in policy_tables.load("file_soundness")["kinds"].items()
}


def _checker(name: str, how: str, runs: Condition, *kinds: str) -> Tool:
    """A tool that checks `kinds` (every kind when none is given), suggested as `how`."""
    checked = kinds or tuple(KINDS)

    def run() -> Run:
        return provided(SOUNDNESS, *checked)

    return Tool(name=name, languages=frozenset(), can={SOUNDNESS: dict.fromkeys(checked, how)}, claims=when(runs, run))


CLAMAV = _checker("ClamAV", "ClamAV (clamscan -r .)", starts(("clamscan",), ("clamdscan",)))
YARA = _checker("YARA", "YARA", starts(("yara",)))
IMAGEMAGICK = _checker(
    "ImageMagick",
    "magick identify -regard-warnings",
    any_of(starts(("magick", "identify")), all_of(starts(("identify",)), with_option("-regard-warnings"))),
    "image",
)
PNGCHECK = _checker("pngcheck", "pngcheck", starts(("pngcheck",)), "image")
JPEGINFO = _checker("jpeginfo", "jpeginfo", starts(("jpeginfo",)), "image")
QPDF = _checker("qpdf", "qpdf --check", all_of(starts(("qpdf",)), with_option("--check")), "PDF document")
VERAPDF = _checker("veraPDF", "veraPDF", starts(("verapdf",)), "PDF document")
FONTBAKERY = _checker("fontbakery", "fontbakery", starts(("fontbakery",)), "font")
FFPROBE = _checker("ffprobe", "ffprobe -v error", starts(("ffprobe",)), "audio or video")
GLTF_VALIDATOR = _checker(
    "glTF Validator", "gltf_validator", starts(("gltf_validator",), ("gltf-validator",)), "3D model"
)

__all__ = [
    "CLAMAV",
    "FFPROBE",
    "FONTBAKERY",
    "GLTF_VALIDATOR",
    "IMAGEMAGICK",
    "JPEGINFO",
    "KINDS",
    "PNGCHECK",
    "QPDF",
    "SOUNDNESS",
    "VERAPDF",
    "YARA",
]
