from __future__ import annotations

from emptyproof.facts.fuzzing import FUZZ
from emptyproof.judging import answered_check
from emptyproof.policy.fuzzing import judge_fuzzing_runs
from emptyproof.questions.fuzzing import fuzzing

fuzz_testing = answered_check(
    name="fuzz-testing",
    description="Fuzz targets exist (e.g. libFuzzer, cargo-fuzz, atheris, Go fuzzing) and CI runs them",
    aspect=FUZZ,
    answers=fuzzing,
    judge=judge_fuzzing_runs,
)
