"""Mutation testing as a tool aspect: a run tests the mutants of the code, incrementally when only changed code is
mutated. A run that nothing fails CI on the survivors of only reports them (`policy/mutation.toml`, #556)."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from typing import Any

from project_validator import policy_tables
from project_validator.facts import NOTHING, Command, Facts, Setting, resolved
from project_validator.facts.arguments import has_option, option_values, program, starts_with
from project_validator.facts.exit_status import AFTER_MERGE, ON_LABEL, TESTED
from project_validator.facts.numbers import not_numbers, number
from project_validator.facts.pins import normal, pins
from project_validator.facts.tools import (
    RUNS,
    Claim,
    Definition,
    Run,
    Tool,
    advisory_of,
    provided,
    settings_read,
    starts,
)

MUTATION = "mutation"
# A Stryker skip marker (StrykerJS, Stryker.NET): `// Stryker disable [next-line|once] <mutators|all>[: reason]`.
STRYKER_DISABLE = re.compile(
    r"(?://|/\*)\s*Stryker\s+disable(?:\s+(?:next-line|once))?\s+(?P<codes>[\w, ]+?)\s*"
    r"(?::(?P<reason>[^\n*]*))?(?:\*/|$)",
    re.IGNORECASE | re.MULTILINE,
)
INCREMENTAL = "incremental"


def mutation_tool(
    *,
    name: str,
    languages: frozenset[str],
    how: str,
    runs: Claim,
    reads: tuple[str, ...] = (),
    defined: Definition | None = None,
    incremental_how: str = "",
) -> Tool:
    """A mutation tool for `languages`: `how` to run it, and `incremental_how` to run it on changed code only."""
    levels = {RUNS: how, **({INCREMENTAL: incremental_how} if incremental_how else {})}
    return Tool(
        name=name,
        languages=languages,
        can={MUTATION: levels},
        claims=survivors_fail(name, runs),
        reads=reads,
        definitions={MUTATION: defined} if defined else NOTHING,
    )


def mutated(*, incremental: bool = False, read: Iterable[Setting | str] = (), heuristic: bool = False) -> Run:
    return provided(MUTATION, RUNS, INCREMENTAL if incremental else None, read=read, heuristic=heuristic)


def incremental_when(*prefix: str, options: tuple[str, ...]) -> Claim:
    """Claim commands starting with `prefix`; incremental when one of `options` is given (alone, `=value` or
    `:value`)."""
    starting = starts(prefix)

    def claim(command: Command, _facts: Facts) -> Run | None:
        if not starting(command):
            return None
        argv = resolved(command)
        # Stryker.NET also takes `--since:main`, which `has_option` does not see.
        return mutated(
            incremental=has_option(argv, *options) or any(word.partition(":")[0] in options for word in argv)
        )

    return claim


# How the reason starts for a run that nothing fails CI on the survivors of.
REPORTS = "it only reports surviving mutants"


def gate_table(tool: str) -> Mapping[str, Any]:
    """How `tool` fails CI on surviving mutants (`policy/mutation.toml`); empty for a tool not listed."""
    tools: Mapping[str, Mapping[str, Any]] = policy_tables.load("mutation")["tools"]
    return tools.get(tool, {})


def survivors_fail(tool: str, claim: Claim) -> Claim:
    """`claim`, with its runs report-only when nothing fails CI on their survivors, and unknown when a threshold's
    value is not known."""

    def claims(command: Command, facts: Facts) -> Run | None:
        run = claim(command, facts)
        if run is None:
            return None
        why, unknown = _unfailing(gate_table(tool), tool, command, facts)
        if unknown:
            return replace(run, provides={MUTATION: frozenset()}, unsettled=unknown)
        return replace(run, advisory=f"{REPORTS}: {why}") if why else run

    return claims


type _Given = tuple[str, object, str]  # name, value, where ("" on the command line)


def _unfailing(table: Mapping[str, Any], tool: str, command: Command, facts: Facts) -> tuple[str, str]:
    """(why a run fails CI on no survivor, else ""; why that is not known, else "")."""
    argv = resolved(command)
    if program(argv) in table.get("never", ()):
        return f"{program(argv)} never fails on them", ""
    gates: Mapping[str, Mapping[str, float]] = table.get("gates", {})
    given = [*_options_given(argv, gates), *_settings_given(tool, command, facts, gates)]
    if given:
        return _judged_gates(given, gates)
    if allowed := next((option for option in table.get("allows", ()) if has_option(argv, option)), None):
        return f"{allowed} lets them pass", ""
    if _fails_by_default(table, facts) or _checked(table.get("checks", ()), command, facts):
        return "", ""
    return table.get("alone") or f"no {' or '.join(gates)} set", ""


def _fails_by_default(table: Mapping[str, Any], facts: Facts) -> bool:
    """Whether a run fails on survivors with nothing set: the tool does, or the project pins it only below the major
    version that stopped (mutmut 2)."""
    if (before := table.get("fails_before")) is None:
        return bool(table.get("fails", False))
    versions = pins(facts).get(normal(before["package"]), set())
    majors = [int(found[0]) for version in versions if (found := re.match(r"\d+", version))]
    return bool(majors) and all(major < before["major"] for major in majors)


def _options_given(argv: tuple[str, ...], gates: Mapping[str, object]) -> Iterator[_Given]:
    for name in (name for name in gates if name.startswith("-")):
        # Stryker.NET also takes `--break-at:60`.
        colon = [word.partition(":")[2] for word in argv[1:] if word.startswith(f"{name}:")]
        yield from ((name, value, "") for value in (*option_values(argv, name), *colon))


def _settings_given(tool: str, command: Command, facts: Facts, gates: Mapping[str, object]) -> Iterator[_Given]:
    """The gates set in the tool's settings where the command runs, at the root, or in a file it names."""
    named = {posixpath.normpath(posixpath.join(command.directory or ".", word)) for word in resolved(command)[1:]}
    found = (*settings_read(tool, command, facts), *(found for found in facts.settings(tool) if found.path in named))
    for setting in dict.fromkeys(found):
        if setting.key in gates and not setting.key.startswith("-"):
            yield setting.key, setting.value, f" in {setting.path}"


def _judged_gates(given: list[_Given], gates: Mapping[str, Mapping[str, float]]) -> tuple[str, str]:
    """A gate given at a value that fails on survivors wins; else none gates, unless a value is unknown."""
    if any(_gates(value, gates[name]) for name, value, _ in given):
        return "", ""
    # null is Stryker's own "never fail"; another value that is no number is not known (`$BREAK`).
    unknown = [
        f"{name} is {value}{where}" for name, value, where in given if value is not None and number(value) is None
    ]
    none = "; ".join(f"{name} of {_shown(value)}{where} fails on none" for name, value, where in given)
    return none, not_numbers("it fails on surviving mutants", unknown)


def _shown(value: object) -> str:
    return "null" if value is None else str(value)


def _gates(value: object, bound: Mapping[str, float]) -> bool:
    found = number(value)
    if found is None:
        return False
    return found > bound["above"] if "above" in bound else found < bound["below"]


def _checked(checks: Iterable[Mapping[str, Any]], command: Command, facts: Facts) -> bool:
    """Whether a command in the run's job fails CI on the survivors (see `checks` in `policy/mutation.toml`)."""
    passing = frozenset(policy_tables.load("mutation")["passes_through"])
    others = [
        other
        for other in facts.of(Command)
        if other.job == command.job
        and other != command
        and program(resolved(other)) not in passing
        and _can_fail(other)
    ]
    return any(_checks(check, other, resolved(command)) for check in checks for other in others)


def _can_fail(command: Command) -> bool:
    """Whether the command's failure fails CI, or the script tests its status (`if`, `!`, `&&`); late (after merge)
    is judged with the run."""
    why = advisory_of(command)
    return not why or why in TESTED or why.startswith((AFTER_MERGE, ON_LABEL))


def _checks(check: Mapping[str, Any], command: Command, run: tuple[str, ...]) -> bool:
    """Whether `command` is the `check` of the survivors the run `run` leaves."""
    argv = resolved(command)
    if "program" in check:
        if starts_with(argv, tuple(check["program"])) is None:
            return False
        gates = check["gates"]  # a program checks by its gates
        return any(_gates(value, gates[name]) for name, value, _ in _options_given(argv, gates))
    if "fed_by" in check:
        fed = tuple(check["fed_by"])
        substitution = re.compile(r"\$\(\s*" + r"\s+".join(map(re.escape, fed)) + r"\b")
        return any(piped[: len(fed)] == fed for piped in command.piped) or any(
            substitution.search(word) for word in command.argv
        )
    if "reads_output" in check:
        reports = {report for report in option_values(run, *check["reads_output"]) if report}
        return any(word in reports or word.endswith(tuple(f"/{report}" for report in reports)) for word in argv[1:])
    return any(check["reads"] in word for word in argv)


__all__ = [
    "INCREMENTAL",
    "MUTATION",
    "REPORTS",
    "RUNS",
    "STRYKER_DISABLE",
    "gate_table",
    "incremental_when",
    "mutated",
    "mutation_tool",
    "survivors_fail",
]
