"""compile_commands.json is exported for clang tooling: CMAKE_EXPORT_COMPILE_COMMANDS in CMake files, a preset or
the command line; Meson always writes it."""

from __future__ import annotations

from emptyproof.facts.practices import PracticeName, handled
from emptyproof.judging import answered_check
from emptyproof.policy.practices import judge_any_one
from emptyproof.questions.practices import compile_commands_answers

compile_commands = answered_check(
    name=PracticeName.COMPILE_COMMANDS,
    description="compile_commands.json is exported (CMAKE_EXPORT_COMPILE_COMMANDS; Meson always writes it)",
    languages=handled(PracticeName.COMPILE_COMMANDS),
    answers=compile_commands_answers,
    judge=judge_any_one,
)
