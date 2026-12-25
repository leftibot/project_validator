"""Static analysis and type checking as tool aspects.

An analyzer's `Definition` is where the project defines its checks (a `.clang-tidy`). A type checker provides
`type-check` at `checks`, and also at `strict` in its strict mode.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace

from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.arguments import has_option
from project_validator.facts.formatting import changes_kept
from project_validator.facts.tools import CORRECTS, Claim, Definition, Run, Tool, defined_by, provided

ANALYSIS = "analysis"
TYPE_CHECK = "type-check"
# The one level of analysis: the run checks the code.
CHECKS = "checks"


class Strictness(enum.StrEnum):
    """`checks`: the type checker runs. `strict`: in its strict mode."""

    CHECKS = CHECKS
    STRICT = "strict"


def analyzer(
    *,
    name: str,
    languages: frozenset[str],
    how: str,
    analyses: Claim,
    rules: Definition | None = None,
    reads: tuple[str, ...] = (),
    required: bool = False,
) -> Tool:
    """A static analyzer: `how` to run it and `rules`, where the project defines its checks (needed when its defaults
    are not worth running). A `required` analyzer finds what others miss, so it must run too."""
    return Tool(
        name=name,
        languages=languages,
        can={ANALYSIS: {CHECKS: how}},
        claims=analyses,
        reads=reads,
        definitions={ANALYSIS: rules or defined_by()},
        required=frozenset({ANALYSIS}) if required else frozenset(),
    )


def analysed(*, read: Iterable[Setting | str] = (), heuristic: bool = False, advisory: str = "") -> Run:
    """A static analyzer's run; an `advisory` one never fails (see `Run.advisory`)."""
    return replace(provided(ANALYSIS, CHECKS, read=read, heuristic=heuristic), advisory=advisory)


def fixes(command: Command, facts: Facts, options: Iterable[str]) -> str:
    """Why a linter run fixing what it can (one of `options`) is weaker (see `unkept`); "" otherwise."""
    return unkept(command, facts) if has_option(resolved(command), *options) else ""


def unkept(command: Command, facts: Facts) -> str:
    """Why a linter run that fixes what it can is weaker: unless its fixes fail the job or land in the change, it
    fails only on what it cannot fix (docs/rules.md section 8, fix mode); "" otherwise."""
    return "" if changes_kept(command, facts).enforced else CORRECTS


def lints(runs: Callable[[Command], bool], fixing: Iterable[str] = ()) -> Claim:
    """Claim the linter runs `runs` accepts; one given a `fixing` option is weaker (see `fixes`)."""
    options = tuple(fixing)
    return lambda command, facts: analysed(advisory=fixes(command, facts, options)) if runs(command) else None


def type_checker(
    *,
    name: str,
    languages: frozenset[str],
    can: Mapping[Strictness, str],
    checks: Claim,
    configuration: Definition | None = None,
    reads: tuple[str, ...] = (),
) -> Tool:
    """A type checker: `can` maps each strictness to how to ask for it; `configuration` is where it is configured."""
    return Tool(
        name=name,
        languages=languages,
        can={TYPE_CHECK: {str(level): how for level, how in can.items()}},
        claims=checks,
        reads=reads,
        definitions={TYPE_CHECK: configuration or defined_by()},
    )


def type_checked(*, strict: bool, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(
        TYPE_CHECK, Strictness.CHECKS, Strictness.STRICT if strict else None, read=read, heuristic=heuristic
    )


__all__ = [
    "ANALYSIS",
    "CHECKS",
    "TYPE_CHECK",
    "Strictness",
    "analysed",
    "analyzer",
    "fixes",
    "lints",
    "type_checked",
    "type_checker",
    "unkept",
]
