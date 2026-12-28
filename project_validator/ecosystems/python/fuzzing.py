"""Python's fuzzing: atheris fuzz targets, run as scripts, and Hypothesis property tests."""

from __future__ import annotations

import re

from project_validator.ecosystems.python import PYTHON_ONLY, coverage_runs, python_runs
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.fuzzing import FuzzTargets, PropertyTests, fuzz_kinds, fuzzed, fuzzer
from project_validator.facts.paths import joined
from project_validator.facts.testing import TestFile
from project_validator.facts.tools import Run

PYTHON_FUZZ_TARGETS = FuzzTargets(
    name="atheris fuzz targets (atheris.Setup or atheris.Fuzz)",
    languages=PYTHON_ONLY,
    path=re.compile(r"\.py$"),
    contains=re.compile(r"^\s*atheris\.(?:Setup|Fuzz)\(", re.MULTILINE),
)
PYTHON_PROPERTY_TESTS = PropertyTests(
    name="Hypothesis tests",
    languages=PYTHON_ONLY,
    path=re.compile(r"\.py$"),
    contains=re.compile(r"^\s*from hypothesis import|^\s*import hypothesis\b|@given\(", re.MULTILINE),
)


def _script_run(argv: tuple[str, ...]) -> str | None:
    """The script a command runs with Python: `python <script>` or `coverage run <script>`; `-m`, `-c` or `-`, which
    name no fuzz target, for a module, code or standard input."""
    run = python_runs(argv) or coverage_runs(argv)
    return run[0] if run else None


def _runs_target(command: Command, facts: Facts) -> Run | None:
    """`python <fuzz target>.py` (or `coverage run ...`); an unresolved path counts, heuristically, if it says fuzz."""
    script = _script_run(resolved(command))
    if script is None:
        return None
    if "${" in script or "$(" in script:
        return fuzzed(heuristic=True) if "fuzz" in script.lower() else None
    path = joined(command.directory, script.replace("\\", "/"))
    targets = {test.origin.path for test in facts.of(TestFile) if test.kind in fuzz_kinds()}
    return fuzzed() if path in targets else None


ATHERIS = fuzzer(
    name="atheris",
    languages=PYTHON_ONLY,
    how="python <fuzz target>.py",
    runs=_runs_target,
    targets=(PYTHON_FUZZ_TARGETS,),
)
