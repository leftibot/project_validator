"""Copy-paste detection as a tool aspect: a run fails CI on duplicated code (e.g. PMD CPD, jscpd)."""

from __future__ import annotations

from emptyproof.facts.tools import Run, provided

COPY_PASTE = "copy-paste"
DETECTED = "detected"


def detected() -> Run:
    return provided(COPY_PASTE, DETECTED)


__all__ = ["COPY_PASTE", "DETECTED", "detected"]
