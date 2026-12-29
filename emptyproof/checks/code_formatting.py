from __future__ import annotations

from emptyproof.facts.formatting import FORMAT
from emptyproof.judging import answered_check
from emptyproof.policy.formatting import judge_formatting
from emptyproof.questions.formatting import formatting

code_formatting = answered_check(
    name="code-formatting",
    description="Formatting is defined (e.g. .clang-format, ruff, rustfmt) and CI enforces it",
    aspect=FORMAT,
    answers=formatting,
    judge=judge_formatting,
)
