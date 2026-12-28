"""Inline suppressions that breach a check (docs/rules.md section 7): one that names no rule its syntax could name,
or gives no reason, fails the check of the tool it silences for the unit holding it, naming file and line.

`policy/suppression_checks.toml` says which check each tool's suppressions breach. A suppression counts only where CI
runs the tool it silences (or one obeying its syntax); a compiler's wherever the code is built.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache

from project_validator import policy_tables
from project_validator.core import Result, Status, lost, relined
from project_validator.facts import Facts
from project_validator.facts.structure import SourceFile
from project_validator.facts.suppressions import FILE, Disabled, Suppression, Suppressions, known_markers
from project_validator.facts.tools import known_tools
from project_validator.questions.reach import product_files
from project_validator.test_idioms import TestCode

# Breaches named in a result's details; the rest are counted.
_SHOWN = 5


@dataclass(frozen=True, slots=True)
class _Policy:
    checks: Mapping[str, str]
    honoured_by: Mapping[str, tuple[str, ...]]
    unnamed: frozenset[str]
    always: frozenset[str]


@cache
def _policy() -> _Policy:
    table = policy_tables.load("suppression_checks")
    return _Policy(
        checks=dict(table["checks"]),
        honoured_by={tool: tuple(names) for tool, names in table["honoured_by"].items()},
        unnamed=frozenset(table["unnamed"]["tools"]),
        always=frozenset(table["always"]["tools"]),
    )


def honoured(tool: str, ran: Iterable[str]) -> bool:
    """Whether CI runs `tool`, or a tool obeying its suppressions, or it needs no run of its own."""
    policy = _policy()
    return tool in policy.always or not {tool, *policy.honoured_by.get(tool, ())}.isdisjoint(ran)


# Why a suppression breaches its check: the first fault found (one naming no rule may give no reason too).
_NO_RULE = "names no rule"
_NO_REASON = "gives no reason"


def _breach(found: Suppression, tool: str) -> str:
    """Why `found` breaches its check, or "" when it is an allowed exception."""
    if not found.rules and tool not in _policy().unnamed:
        return _NO_RULE
    return "" if found.justified else _NO_REASON


def _enforced(facts: Facts, suppressions: Suppressions) -> bool:
    """Whether CI makes every suppression of its marker give a reason in its file (clippy's
    `undocumented_unsafe_blocks` denied for `unsafe`)."""
    return any(
        marker.enforced(facts, suppressions.origin.path)
        for marker in known_markers()
        if marker.tool == suppressions.tool and marker.enforced is not None
    )


def allowed(suppressions: Suppressions, facts: Facts) -> Iterator[Suppression]:
    """The allowed exceptions among `suppressions`: they weaken their tool's strength, where one that breaches loses
    its file's lines instead (#932)."""
    enforced = _enforced(facts, suppressions)
    return (found for found in suppressions.found if enforced or not _breach(found, suppressions.silenced(found)))


def _unreasoned(disabled: Disabled) -> bool:
    """Whether a rule configuration switches off is a suppression that breaches its tool's check where it covers
    product code: off for some paths, with no reason beside it (docs/rules.md section 7). Every rule off for them
    puts them out of reach instead (`Disabled.excludes`)."""
    return (
        disabled.scope == FILE
        and not disabled.excludes
        and not disabled.justified
        and disabled.tool in _policy().checks
    )


def costs_lines(disabled: Disabled, facts: Facts) -> bool:
    """Whether `disabled` costs product files' lines rather than its tool's strength: it breaches its check there
    (#932), or puts them out of the tool's reach (`Disabled.excludes`, #962). One covering test code alone, or no
    file, weakens the tool instead."""
    # A rule wrong for tests, off for tests alone (`TestCode.free`), covers no product file's rule.
    tests = facts.once(TestCode)
    if not (disabled.excludes or _unreasoned(disabled)):
        return False
    languages = facts.once(_languages).get(disabled.tool, frozenset())
    return any(
        _covered(disabled, tests, product_files(language, None, facts, auxiliary=None)) for language in languages
    )


def _languages(_facts: Facts) -> dict[str, frozenset[str]]:
    return {tool.name: tool.languages for tool in known_tools()}


def _covered(disabled: Disabled, tests: TestCode, sources: Iterable[SourceFile]) -> tuple[str, ...]:
    """The paths of `sources` `disabled` switches its rule off for: in a test file, a rule wrong for tests is none."""
    rule = disabled.diagnostic
    return tuple(
        sorted(
            source.path
            for source in sources
            if disabled.covers(source.path) and tests.counted(disabled.tool, source.path, (rule,))
        )
    )


def breaches(facts: Facts, language: str, unit: str, check: str, ran: tuple[str, ...]) -> Iterator[str]:
    """Each suppression in `unit`'s `language` product files that breaches `check`, as `path:line: tool ... why`, or
    for one in configuration, `settings file: tool rule off for glob ... why`."""
    return (said for _, said in _breaching(facts, language, unit, check, ran, ()))


def breaching_files(
    facts: Facts, language: str, unit: str, check: str, ran: tuple[str, ...], auxiliary: tuple[str, ...] = ()
) -> frozenset[str]:
    """The files of `breaches` (in the `auxiliary` code an answer is about, see `product_files`)."""
    return frozenset(path for paths, _ in _breaching(facts, language, unit, check, ran, auxiliary) for path in paths)


type _Breach = tuple[tuple[str, ...], str]


def _breaching(
    facts: Facts, language: str, unit: str, check: str, ran: tuple[str, ...], auxiliary: tuple[str, ...]
) -> Iterator[_Breach]:
    """Each breach of `check` in `unit`'s `language` product files (or its `auxiliary` code), as the paths it covers
    and what `breaches` says of it."""
    sources = product_files(language, unit, facts, auxiliary=auxiliary)
    tests = facts.once(TestCode)
    yield from _inline(facts, {source.path for source in sources}, check, ran, tests)
    yield from _configured(facts, sources, check, ran, tests)


def _configured(
    facts: Facts, sources: list[SourceFile], check: str, ran: tuple[str, ...], tests: TestCode
) -> Iterator[_Breach]:
    """Each rule configuration switches off for some paths with no reason beside it, covering some of `sources`: a
    suppression for the files it covers (docs/rules.md section 7). A rule wrong for test code, off only for tests, is
    none (`TestCode.free`)."""
    for disabled in facts.of(Disabled):
        tool = disabled.tool
        if (
            not _unreasoned(disabled)
            or _policy().checks[tool] != check
            or not honoured(tool, ran)
            or tests.free(disabled)
        ):
            continue
        rule = disabled.diagnostic
        if covered := _covered(disabled, tests, sources):
            # An exclusion names its paths alone (cargo-mutants' `exclude_globs`).
            what = tool if rule == disabled.glob else f"{tool} {rule}"
            yield covered, f"{disabled.origin.path}: {what} off for {disabled.glob} {_NO_REASON}"


def _inline(facts: Facts, paths: set[str], check: str, ran: tuple[str, ...], tests: TestCode) -> Iterator[_Breach]:
    """Each inline suppression in `paths` that breaches `check`."""
    seen: set[tuple[str, int]] = set()
    for suppressions in facts.of(Suppressions):
        path = suppressions.origin.path
        if path not in paths or _enforced(facts, suppressions):
            continue
        for found in suppressions.found:
            tool = suppressions.silenced(found)
            if _policy().checks.get(tool) != check or not honoured(tool, ran) or (path, found.line) in seen:
                continue
            if why := _breach(found, tool):
                if found.rules and not tests.counted(tool, path, found.rules):
                    continue  # rules wrong for test code, in a test file: no suppression (#558)
                seen.add((path, found.line))
                yield (path,), f"{path}:{found.line}: {found.what or f'a {tool} suppression'} {why}"


def breached(
    result: Result,
    facts: Facts,
    language: str,
    unit: str,
    check: str,
    ran: tuple[str, ...],
    auxiliary: tuple[str, ...] = (),
) -> Result:
    """A pass, warning or unknown that fails for the suppressions in the unit (or its `auxiliary` code) that breach
    `check`, naming them: a defect the repository shows fails whatever is unknown (docs/rules.md section 1, rule 1)."""
    if result.status in (Status.FAIL, Status.SKIP) or not check:
        return result
    breaching = tuple(_breaching(facts, language, unit, check, ran, auxiliary))
    if not breaching:
        return result
    found = tuple(said for _, said in breaching)
    more = len(found) - _SHOWN
    said = (*found[:_SHOWN], *([f"and {more} more"] if more > 0 else ()))
    message = f"{result.message}, but {_faults(found)}"
    # A breaching file's lines fill nothing; the rest keep what they fill (an unknown: what the known facts earn, #932).
    lines = {source.path: source.lines for source in product_files(language, unit, facts, auxiliary=auxiliary)}
    gone = sum(lines[path] for path in {path for paths, _ in breaching for path in paths})
    kept = lost(result.histogram, 1 - gone / sum(lines.values()))  # a breaching file holds a line at least (#937)
    return relined(result.with_details(*said), kept, status=Status.FAIL, message=message, causes=())


def _faults(found: tuple[str, ...]) -> str:
    """Each fault counted on its own: `11 suppressions name no rule and 1 gives no reason`."""
    counts = [(count, why) for why in (_NO_RULE, _NO_REASON) if (count := sum(map(_ends(why), found)))]
    said = [f"{count} {why if count == 1 else _plural(why)}" for count, why in counts]
    first, _, rest = said[0].partition(" ")
    said[0] = f"{first} suppression{'s' * (counts[0][0] > 1)} {rest}"
    return " and ".join(said)


def _ends(why: str) -> Callable[[str], bool]:
    return lambda detail: detail.endswith(why)


def _plural(why: str) -> str:
    """`names no rule` said of several: `name no rule`."""
    verb, _, rest = why.partition(" ")
    return f"{verb.removesuffix('s')} {rest}"


__all__ = ["allowed", "breached", "breaches", "breaching_files", "costs_lines"]
