"""Code compiles without compiler extensions: -std=c++NN not -std=gnu++NN, -std=cNN not -std=gnuNN, a standard
-std= for Fortran."""

from __future__ import annotations

from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_any_one
from emptyproof.questions.practices import practice_answers

compiler_extensions = answered_check(
    name=PracticeName.EXTENSIONS,
    description="Compiler extensions are disabled (-std=c++NN or -std=cNN rather than -std=gnu++NN or -std=gnuNN)",
    languages=handled(PracticeName.EXTENSIONS),
    answers=practice_answers(PracticeName.EXTENSIONS),
    judge=judge_any_one,
    aliases=("cxx-extensions",),
)
