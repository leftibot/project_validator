"""Next-step hints (upstream #484): a result's first detail that says what to do, fitted to the project.

Policies word advice generically; `fitted` adapts it using `policy/hints.toml`: a placeholder (`<your .asd file>`)
becomes the project's file when exactly one fits, a phrase becomes its own tool's (Eldev, not Eask), and an
alternative for a build system it lacks (`(Meson: …)`) is dropped. So a hint never names an invented file, or a
build system or tool the project lacks.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from emptyproof import policy_tables
from emptyproof.core import Context, ExtractionError, Result, reworded
from emptyproof.facts.roles import role
from emptyproof.facts.structure import BuildFile, Unit

_TABLE = policy_tables.load("hints")
ADVICE: frozenset[str] = frozenset(_TABLE["advice"])
# A detail's language or CI provider label (`Elixir: `).
_LABEL = re.compile(r"^[^:]{1,40}: ")
_WORD = re.compile(r"[A-Za-z]+")


def says_what_to_do(detail: str) -> bool:
    """Whether `detail` is advice (`consider running gcovr in CI`, `Elixir: commit mix.lock`), not what was found."""
    for text in (detail, _LABEL.sub("", detail, count=1)):
        if (word := _WORD.match(text)) is not None and word[0].lower() in ADVICE:
            return True
    return False


def hint(details: Sequence[str]) -> str:
    """The first detail that says what to do, else ""."""
    return next((detail for detail in details if says_what_to_do(detail)), "")


# A build system's setting in a hint: text without parentheses or semicolons, plus parenthesised parts.
_SETTING = r"[^();]*(?:\([^()]*\)[^();]*)*"


def _alternative(system: str) -> re.Pattern[str]:
    """A build system's parenthesised alternative in a hint: `(Meson: …)`, `(CMake: …; ` or `; Meson: …`."""
    said = rf"{re.escape(system)}: {_SETTING}"
    return re.compile(rf"\s*\({said}\)|(?<=\(){said};\s*|;\s*{said}(?=[;)])")


_ALTERNATIVES = {system: _alternative(system) for system in _TABLE["alternatives"]}


def _fits(context: Context, path: str, rule: Mapping[str, str]) -> bool:
    if not fnmatchcase(PurePosixPath(path).name, rule["glob"]) or role(path) != "product":
        return False
    return "contains" not in rule or re.search(rule["contains"], context.project.read_text(path)) is not None


def _filled(context: Context, placeholder: str) -> str:
    """The project's one file fitting a placeholder, else the placeholder."""
    rule = _TABLE["placeholders"][placeholder]
    found = [path for path in context.project.tracked_files() if _fits(context, path, rule)]
    if len(found) != 1:
        return placeholder
    return PurePosixPath(found[0]).stem if rule.get("part") == "stem" else found[0]


def _has(context: Context, name: str) -> bool:
    """Whether any unit has file `name` at its top."""
    units = {fact.directory for fact in context.facts.of(Unit)} | {"."}
    return any(context.project.exists(str(PurePosixPath(unit, name))) for unit in units)


def _fitter(context: Context) -> Callable[[str], str]:
    """The function that fits advice to the project, made once a run."""
    return context.facts.shared("hints.fitter", lambda: _new_fitter(context))


def _new_fitter(context: Context) -> Callable[[str], str]:
    facts = context.facts
    built_with = {fact.build_system for fact in facts.of(BuildFile)}
    dropped = [pattern for system, pattern in _ALTERNATIVES.items() if system not in built_with]
    phrases = [pair for runner in _TABLE["runners"] if _has(context, runner["file"]) for pair in runner["phrases"]]
    placeholders: dict[str, str] = {}

    def fit(detail: str) -> str:
        for pattern in dropped:
            detail = pattern.sub("", detail)
        for phrase, own in phrases:
            detail = detail.replace(phrase, own)
        for placeholder in (name for name in _TABLE["placeholders"] if name in detail):
            if placeholder not in placeholders:
                placeholders[placeholder] = _filled(context, placeholder)
            detail = detail.replace(placeholder, placeholders[placeholder])
        return detail

    return fit


def _refitted(result: Result, fit: Callable[[str], str]) -> Result:
    details = tuple(reworded(fit(detail), detail) if says_what_to_do(detail) else detail for detail in result.details)
    places = tuple(replace(place, result=_refitted(place.result, fit)) for place in result.places)
    if details == result.details and not places:
        return result
    return replace(result, details=details, places=places)


def fitted(result: Result, context: Context) -> Result:
    """`result` with its and its places' advice fitted; unchanged if the facts could not be extracted."""
    try:
        fit = _fitter(context)
    except ExtractionError:
        return result
    return _refitted(result, fit)


__all__ = ["ADVICE", "fitted", "hint", "says_what_to_do"]
