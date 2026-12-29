"""In-source builds are prevented: CMake stops when source and binary directories are equal, or
CMAKE_DISABLE_IN_SOURCE_BUILD is set; Meson always builds out of source."""

from __future__ import annotations

from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_any_one
from emptyproof.questions.practices import out_of_source_answers

out_of_source_build = answered_check(
    name=PracticeName.OUT_OF_SOURCE,
    description="The build prevents in-source builds (CMAKE_SOURCE_DIR compared with CMAKE_BINARY_DIR; Meson "
    "always does)",
    languages=handled(PracticeName.OUT_OF_SOURCE),
    answers=out_of_source_answers,
    judge=judge_any_one,
)
