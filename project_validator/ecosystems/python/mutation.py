"""Python's mutation testing tools (mutmut, cosmic-ray, mutatest), the settings that configure mutmut, and its skip
marker, a suppression (docs/rules.md section 7)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from project_validator.ecosystems.python import PYTHON_ONLY
from project_validator.facts import Command, Fact, Facts, resolved
from project_validator.facts.mutation import mutated, mutation_tool
from project_validator.facts.settings import SettingsReader, ini_settings, toml_settings
from project_validator.facts.suppressions import Marker
from project_validator.facts.tools import Run, defined_by, starts, when


def _read_mutmut(path: str, text: str) -> Iterable[Fact]:
    if path.endswith("pyproject.toml"):
        return toml_settings("mutmut", path, text, "tool", "mutmut")
    return ini_settings("mutmut", path, text, lambda section: "" if section == "mutmut" else None)


MUTMUT_SETTINGS = SettingsReader(name="mutmut", files=("pyproject.toml", "setup.cfg"), read=_read_mutmut)


def _names_mutants(argv: tuple[str, ...]) -> bool:
    """Whether `mutmut run` names mutants: a word that is not an option or a value after one (`--max-children 4`)."""
    words = argv[2:]
    return any(
        not word.startswith("-") and not (index and words[index - 1].startswith("-") and "=" not in words[index - 1])
        for index, word in enumerate(words)
    )


def _mutmut(command: Command, _facts: Facts) -> Run | None:
    if not starts(("mutmut", "run"))(command):
        return None
    incremental = _names_mutants(resolved(command))
    return mutated(incremental=incremental, heuristic=incremental)


MUTMUT = mutation_tool(
    name="mutmut",
    languages=PYTHON_ONLY,
    how="mutmut run",
    runs=_mutmut,
    reads=("mutmut",),
    defined=defined_by(settings=("mutmut",)),
    incremental_how="mutmut run <module>.* for the changed modules",
)
# mutmut skips a line marked `# pragma: no mutate`, also after other pragmas (`# pragma: no cover, no mutate`, #904);
# the reason follows it or sits on the line above.
MUTMUT_NO_MUTATE = Marker(
    tool="mutmut",
    languages=PYTHON_ONLY,
    pattern=re.compile(r"#\s*pragma:(?:[^\n#]*?,)?\s*no\s+mutate\b(?P<codes>)(?P<reason>[^\n]*)"),
)
COSMIC_RAY = mutation_tool(
    name="cosmic-ray",
    languages=PYTHON_ONLY,
    how="cosmic-ray exec",
    runs=when(starts(("cosmic-ray", "exec")), mutated),
)
# mutatest reads `[mutatest]` in mutatest.ini, or `[mutatest]` / `[tool:mutatest]` in setup.cfg.
MUTATEST_SETTINGS = SettingsReader(
    name="mutatest",
    files=("mutatest.ini", "setup.cfg"),
    read=lambda path, text: ini_settings(
        "mutatest", path, text, lambda section: "" if section in ("mutatest", "tool:mutatest") else None
    ),
)
MUTATEST = mutation_tool(
    name="mutatest",
    languages=PYTHON_ONLY,
    how="mutatest",
    runs=when(starts(("mutatest",)), mutated),
)
