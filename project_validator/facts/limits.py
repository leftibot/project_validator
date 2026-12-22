"""Function length limits as a tool aspect: a measuring tool given a limit (lizard) or a linter rule
(clang-tidy's readability-function-size).

A linter limits only while its rule is on, by default or through the project's settings.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from project_validator import policy_tables
from project_validator.facts import Command, Facts, Setting
from project_validator.facts.numbers import not_numbers, number
from project_validator.facts.tools import Claim, Definition, Run, Tool, provided
from project_validator.yaml_support import scalar

FUNCTION_LENGTH = "function-length"
# `measures`: the run measures but cannot fail (limit off). `limits`: it fails on a function over its limit.
MEASURES = "measures"
LIMITS = "limits"


def _none(_facts: Facts) -> Sequence[Setting]:
    return ()


def _never(_command: Command) -> bool:
    return False


@dataclass(frozen=True, slots=True, kw_only=True)
class Rule:
    """A linter rule that limits function length.

    `enabled`/`disabled` give the settings that turn it on or off; `default` is its state without either; `flagged`
    says whether a command turns it on (`phpmd src text codesize`); `describe` says how to turn it on.
    """

    describe: str
    enabled: Callable[[Facts], Sequence[Setting]] = _none
    disabled: Callable[[Facts], Sequence[Setting]] = _none
    default: bool = False
    flagged: Callable[[Command], bool] = _never
    # Why its limits let every function through, if they do, and which are no number (see `unlimited`).
    unlimited: Callable[[Facts], tuple[str, str]]


def limited(
    *,
    active: bool = True,
    read: Sequence[Setting | str] = (),
    heuristic: bool = False,
    unlimited: str = "",
    unread: str = "",
) -> Run:
    """A run that limits function length, or only measures it when not `active`. A nonempty `unlimited` makes it
    advisory: its limit lets every function through (upstream #477); a nonempty `unread` names limits that are no
    number, so whether it limits is not known (#812)."""
    run = provided(FUNCTION_LENGTH, MEASURES, LIMITS if active and not unread else None, read=read, heuristic=heuristic)
    run = replace(run, unsettled=not_numbers("it limits function length", filter(None, [unread])))
    return replace(run, advisory=unlimited) if active and unlimited else run


def no_limit(limits: Iterable[tuple[str, float]]) -> str:
    """Why `limits` ((as given, number)) let every function through: each is at least `no_limit_from`
    (policy/thresholds.toml) or negative (off). "" otherwise or for none (upstream #477)."""
    limits = tuple(limits)
    least = policy_tables.load("thresholds")["function_length"]["no_limit_from"]
    if not limits or any(0 <= number < least for _, number in limits):
        return ""
    return f"its limit lets every function through: {', '.join(given for given, _ in limits)}"


def unlimited(tool: str, limits: Mapping[str, int | None]) -> Callable[[Facts], tuple[str, str]]:
    """Why `tool`'s settings let every function through (see `no_limit`), and, unless a number limits, which limits
    are no number (`$LIMIT`: not known, #812).

    `limits` maps a key (matching a setting key or its dotted suffix) to the tool's default limit (None: none).
    Nothing is judged when no limit is set.
    """

    def why(facts: Facts) -> tuple[str, str]:
        found = _limits_set(facts.settings(tool), limits)
        given = [(shown, value) for shown, value in found.values() if value is not None]
        unread = ", ".join(shown for shown, value in found.values() if value is None)
        kept = ((f"{key}: {limit} by default", limit) for key, limit in limits.items() if key not in found and limit)
        unlimited = no_limit((*given, *kept)) if given else ""
        # A limit that is no number settles nothing unless a number limits.
        return ("", unread) if unread and (unlimited or not given) else (unlimited, "")

    return why


def _limits_set(read: Iterable[Setting], limits: Mapping[str, object]) -> dict[str, tuple[str, float | None]]:
    """The first setting of each of `limits`' keys (or a key ending in `.<key>`): (as given, its number or None)."""
    found: dict[str, tuple[str, float | None]] = {}
    for setting in read:
        key = next((key for key in limits if setting.key == key or setting.key.endswith(f".{key}")), None)
        if key is not None:
            found.setdefault(key, (f"{setting.key}: {setting.value}", number(setting.value)))
    return found


def _written(value: object) -> str:
    """A setting's value as its file writes it: `false`, `[a, b]`."""
    if isinstance(value, tuple):
        return f"[{', '.join(map(_written, value))}]"
    return scalar(value)


def _definition(name: str, rule: Rule) -> Definition:
    """Where the project turns `rule` on; a setting turning it off is named in findings (upstream #596)."""
    return Definition(
        found=lambda facts: (setting.path for setting in rule.enabled(facts)),
        default=rule.default,
        describe=rule.describe,
        placeholders=lambda facts: (
            (setting.path, f"{setting.path} turns {name} off ({setting.key}: {_written(setting.value)})")
            for setting in rule.disabled(facts)
        ),
    )


def limiter(
    *, name: str, languages: frozenset[str], how: str, runs: Claim, rule: Rule, reads: tuple[str, ...] = ()
) -> Tool:
    """A linter whose `rule` limits function length, claimed through its own claim `runs`: `how` to run it with the
    rule on."""

    def claims(command: Command, facts: Facts) -> Run | None:
        run = runs(command, facts)
        if run is None:
            return None
        on, off = rule.enabled(facts), rule.disabled(facts)
        active = rule.flagged(command) or bool(on) or (rule.default and not off)
        read: tuple[Setting | str, ...] = (*run.read, *(on or off))
        why, unread = rule.unlimited(facts)
        return limited(active=active, read=read, heuristic=run.heuristic, unlimited=why, unread=unread)

    definition = _definition(name, rule)
    return Tool(
        name=name,
        languages=languages,
        can={FUNCTION_LENGTH: {LIMITS: how}},
        claims=claims,
        reads=reads,
        definitions={FUNCTION_LENGTH: definition},
    )


__all__ = ["FUNCTION_LENGTH", "LIMITS", "MEASURES", "Rule", "limited", "limiter", "no_limit", "unlimited"]
