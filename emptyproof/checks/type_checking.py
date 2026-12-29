"""Dynamically typed code is statically type checked, catching type errors before it runs."""

from __future__ import annotations

from emptyproof.facts.analysis import TYPE_CHECK
from emptyproof.judging import answered_check
from emptyproof.policy.analysis import judge_type_checking
from emptyproof.questions.analysis import type_checking as type_checking_answers

type_checking = answered_check(
    name="type-checking",
    description="CI runs a static type checker on dynamically typed code (e.g. mypy, pyright), ideally strictly",
    aspect=TYPE_CHECK,
    answers=type_checking_answers,
    judge=judge_type_checking,
)
