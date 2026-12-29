"""CI runs a duplicate code detector (e.g. PMD CPD or jscpd) over each language's code in each unit."""

from __future__ import annotations

from emptyproof.facts.copy_paste import COPY_PASTE
from emptyproof.judging import answered_check
from emptyproof.policy.copy_paste import judge_copy_paste
from emptyproof.questions.copy_paste import copy_paste

copy_paste_detection = answered_check(
    name="copy-paste-detection",
    description="CI runs copy-paste detection over each language's code in each unit (e.g. PMD CPD or jscpd)",
    aspect=COPY_PASTE,
    answers=copy_paste,
    judge=judge_copy_paste,
)
