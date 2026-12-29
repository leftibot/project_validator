"""For the shells' `compiler-warnings`: each unit's scripts and what of strict mode each lacks (read by
`ecosystems.shell.strict`)."""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.ecosystems.docker import DOCKERFILE
from emptyproof.ecosystems.shell import SHELL_LANGUAGES
from emptyproof.ecosystems.shell.strict import StrictMode
from emptyproof.facts import Facts
from emptyproof.facts.auxiliary import selectors
from emptyproof.facts.structure import Unit
from emptyproof.facts.tools import owner
from emptyproof.questions import LanguageAnswers, units_of

# The languages whose `compiler-warnings` is strict mode: the shells' scripts, and Dockerfiles' `RUN`s.
STRICT_MODE_LANGUAGES = SHELL_LANGUAGES | {DOCKERFILE}


@dataclass(frozen=True, slots=True, kw_only=True)
class StrictModeAnswer:
    """The scripts of `language` in `unit`, each with what of strict mode it lacks."""

    language: str
    unit: str
    scripts: tuple[tuple[str, str], ...]
    # The scripts that lack only what is past the core of strict mode (see `StrictMode.rest_only`).
    rest_only: frozenset[str] = frozenset()

    def as_dict(self) -> dict[str, object]:
        found: dict[str, object] = {"language": self.language, "unit": self.unit}
        found["scripts"] = [list(script) for script in self.scripts]
        if self.rest_only:
            found["rest_only"] = sorted(self.rest_only)
        return found


def strict_mode_answers(language: str, facts: Facts) -> LanguageAnswers[StrictModeAnswer]:
    units = tuple(unit.directory for unit in facts.of(Unit))  # none: `owner` gives the root
    by_unit: dict[str, list[tuple[str, str]]] = {}
    for found in facts.of(StrictMode):
        if found.language == language:
            by_unit.setdefault(owner(found.origin.path, units), []).append((found.origin.path, found.lacks))
    named = selectors(facts)
    auxiliary: dict[str, set[str]] = {}
    for found in facts.of(StrictMode):
        if found.language == language and (by := named.matching(found.origin.path, language)):
            auxiliary.setdefault(owner(found.origin.path, units), set()).add(by)
    rest_only = frozenset(found.origin.path for found in facts.of(StrictMode) if found.rest_only)
    answers = tuple(
        StrictModeAnswer(
            language=language,
            unit=unit,
            scripts=tuple(sorted(scripts)),
            rest_only=frozenset(path for path, _ in scripts) & rest_only,
        )
        for unit, scripts in sorted(by_unit.items())
    )
    if units_of(language, facts):  # product code has the language: judge its units at full strength
        return LanguageAnswers(language=language, units=answers)
    return LanguageAnswers(
        language=language, units=answers, auxiliary={unit: tuple(sorted(by)) for unit, by in auxiliary.items()}
    )


__all__ = ["STRICT_MODE_LANGUAGES", "StrictModeAnswer", "strict_mode_answers"]
