"""JaCoCo's and Kover's coverage limits in a build, as their settings (#919): a check (`jacoco:check`,
`jacocoTestCoverageVerification`, `koverVerify`) fails CI below one, and with none it fails nothing. A check switched
off (`haltOnFailure`, `failOnViolation`, `warningInsteadOfFailure`, `skip`, `-Djacoco.skip`) fails nothing either, and
a rule turned off has no limits.

A limit on branches gates branch coverage; one on anything else (instructions, lines, methods, classes) gates no finer
than lines (docs/rules.md section 2: enforced line or statement coverage warns).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator
from xml.etree.ElementTree import Element

from project_validator.facts import Facts, Setting
from project_validator.facts.coverage import Gates, Granularity, gated_on
from project_validator.facts.numbers import number
from project_validator.facts.settings import settings

JACOCO, KOVER = "JaCoCo", "Kover"

# Each tool's Maven plugin, its limit element, and the default of what the limit counts.
_POM = {
    "jacoco-maven-plugin": (JACOCO, "limit", "counter", ("minimum", "maximum"), "INSTRUCTION"),
    "kover-maven-plugin": (KOVER, "bound", "coverageUnits", ("minValue", "maxValue"), "LINE"),
}
# The Maven configuration, and the `-D` properties, that switch a tool's check off, with the value that does; set to
# what is not true or false (a property), it may (#812).
_POM_OFF = {
    "jacoco-maven-plugin": {"haltOnFailure": "false", "skip": "true"},
    "kover-maven-plugin": {"warningInsteadOfFailure": "true", "skip": "true"},
}
# A system property set on the command line: `-Dname=value`, or `-Dname` (true).
_DEFINE = re.compile(r"-D([^=]+)(?:=(.*))?")
_PROPERTIES_OFF = {JACOCO: {"jacoco.skip": "true", "jacoco.haltOnFailure": "false"}, KOVER: {"kover.skip": "true"}}


def pom_limits(path: str, artifact: str, plugin: Element) -> Iterator[Setting]:
    """The limits in a POM's JaCoCo or Kover plugin (`artifact`), as `limit.<counter>` settings of the tool.

    Counters are as given: both tools take only the upper-case names.
    """
    if artifact not in _POM:
        return
    tool, element, counted, bounds, default = _POM[artifact]
    for limit in plugin.iterfind(f".//{element}"):
        counter = (limit.findtext(counted) or default).strip()
        found = ((bound, limit.findtext(bound)) for bound in bounds)
        yield from settings(tool, path, ((f"limit.{counter}", _bound(bound, value)) for bound, value in found if value))
    for name, off in _POM_OFF[artifact].items():
        for switch in plugin.iter(name):
            value = (switch.text or "").strip()
            if value and (key := _switch(off, value.lower())):
                yield from settings(tool, path, [(key, f"{name}: {value}")])


def _switch(off: str, given: str) -> str | None:
    """`off` if `given` is the value `off` that switches a check off, None if the other boolean, else `unsettled`
    (Maven's booleans ignore case: its callers lower them; Kotlin's do not)."""
    if given == off:
        return "off"
    return None if given in ("true", "false") else "unsettled"


def _bound(bound: str, value: str) -> str:
    """A minimum as its number; a maximum (of what is missed) as given, a gate whatever its value."""
    return value.strip() if bound.startswith("min") else f"{bound} {value.strip()}"


# JaCoCo: `limit { counter = 'BRANCH'; minimum = 0.8 }` (`"0.8".toBigDecimal()` in Kotlin).
_JACOCO_LIMIT = re.compile(r"\blimit\s*\{([^{}]*)\}")
_COUNTER = re.compile(r"\bcounter\s*=\s*(?:CounterType\.)?[\"']?(\w+)")
_MINIMUM = re.compile(r"\b(minimum|maximum)\s*=\s*([^\n;}]+)")
# Kover: `minBound(80)`, `minBound(80, CoverageUnit.BRANCH)`, or `bound { minValue = 80; coverageUnits = ... }`.
_MIN_BOUND = re.compile(r"\b(minBound|maxBound)\s*\(\s*([^,)\n]+?)\s*(?:,\s*(?:[\w.]*\.)?(\w+)\s*)?\)")
_KOVER_BOUND = re.compile(r"\bbound\s*\{([^{}]*)\}")
_VALUE = re.compile(r"\b(minValue|maxValue)\s*(?:=|\.set\s*\()\s*([^\n;})]+)")
# A number as Groovy or Kotlin writes it: `0.8`, `"0.8".toBigDecimal()`; anything else is kept as written (#812).
_LITERAL = re.compile(r"""\s*["']?(\d+(?:\.\d+)?)["']?(?:\.toBigDecimal\(\))?\s*""")
_UNITS = re.compile(r"\b(?:coverageUnits|counter|metric)\s*(?:=|\.set\s*\()\s*(?:[\w.]*\.)?(\w+)")
# A check that does not fail the build: JaCoCo's `violationRules { isFailOnViolation = false }`, Kover's
# `verify { warningInsteadOfFailure = true }`.
# A value assigned in a Gradle script: `= value`, or `.set(value)`.
_ASSIGNED = r"\s*(?:=\s*([^\s;}]+)|\.set\s*\(\s*([^\s;()]+(?:\([^()]*\))?)\s*\))"
_OFF = re.compile(rf"\b((?:is)?[Ff]ailOnViolation|warningInsteadOfFailure){_ASSIGNED}")
# A rule, and what turns one off: JaCoCo's `isEnabled = false` (Groovy `enabled`), Kover's `disabled = true`.
_RULE = re.compile(r"\brule\s*(?:\([^()]*\))?\s*\{")
_RULE_OFF = re.compile(rf"\b((?:isE|e)nabled|disabled){_ASSIGNED}")
# The Kover switches, and the value that switches off; JaCoCo's switch off with false.
_GRADLE_OFF = {"warningInsteadOfFailure": (KOVER, "true"), "disabled": (KOVER, "true")}


def gradle_limits(path: str, text: str) -> Iterator[Setting]:
    """The limits in a Gradle script, regex-matched: JaCoCo's `limit` blocks and Kover's bounds, but for those in a
    rule turned off; and the switches that turn its check off."""
    off, unsettled = _rules(text)
    for block in _outside(_JACOCO_LIMIT, text, off):
        counter = found[1] if (found := _COUNTER.search(block)) else "INSTRUCTION"
        yield from _matched(JACOCO, path, counter, _MINIMUM.findall(block))
    for bound in (match for match in _MIN_BOUND.finditer(text) if not _within(match.start(), off)):
        yield from _matched(KOVER, path, bound[3] or "LINE", [(bound[1], bound[2])])
    for block in _outside(_KOVER_BOUND, text, off):
        units = found[1] if (found := _UNITS.search(block)) else "LINE"
        yield from _matched(KOVER, path, units, _VALUE.findall(block))
    for switch in (*_OFF.finditer(text), *unsettled):
        tool, key, named = _gradle_switch(switch)
        if key:
            yield from settings(tool, path, [(key, named)], heuristic=True)


def _rules(text: str) -> tuple[list[range], list[re.Match[str]]]:
    """Where the rules turned off are in a Gradle script (from each such `rule {` to its closing brace), and the
    switches of rules that may be."""
    off: list[range] = []
    unsettled: list[re.Match[str]] = []
    for rule in _RULE.finditer(text):
        span = range(rule.start(), _closing(text, rule.end()))
        for switch in _RULE_OFF.finditer(text, span.start, span.stop):
            key = _gradle_switch(switch)[1]
            off += [span] if key == "off" else []
            unsettled += [switch] if key == "unsettled" else []
    return off, unsettled


def _gradle_switch(switch: re.Match[str]) -> tuple[str, str | None, str]:
    """A Gradle switch's tool, whether it switches off (see `_switch`), and the switch, as written in one line."""
    tool, off = _GRADLE_OFF.get(switch[1], (JACOCO, "false"))
    return tool, _switch(off, switch[2] or switch[3]), re.sub(r"\s+", " ", switch[0])


def _closing(text: str, start: int) -> int:
    """Where the brace opened just before `start` closes (the end of `text` if it does not)."""
    depth = 1
    for at in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[at], 0)
        if not depth:
            return at
    return len(text)


def _outside(pattern: re.Pattern[str], text: str, off: list[range]) -> Iterator[str]:
    """The first group of `pattern`'s matches in `text` outside the spans `off`."""
    return (found[1] for found in pattern.finditer(text) if not _within(found.start(), off))


def _within(at: int, spans: list[range]) -> bool:
    return any(at in span for span in spans)


def _matched(tool: str, path: str, counter: str, bounds: Iterable[tuple[str, str]]) -> Iterator[Setting]:
    literal = ((bound, match[1] if (match := _LITERAL.fullmatch(value)) else value.strip()) for bound, value in bounds)
    return settings(
        tool, path, ((f"limit.{counter}", _bound(bound, value)) for bound, value in literal), heuristic=True
    )


def limited(tool: str, facts: Facts, argv: tuple[str, ...] = ()) -> tuple[Gates, tuple[Setting, ...], str]:
    """What the build's limits of `tool` gate (see `floors`), why low ones gate nothing, the limits read, and why
    whether the check fails the build is unknown; nothing when the build or the command (`argv`) switches the check
    off, named as why."""
    found = facts.where(Setting, tool=tool)
    limits = tuple(setting for setting in found if setting.key.startswith("limit."))
    switches = [setting for setting in found if setting.key in ("off", "unsettled")]
    given = [*((setting.key, str(setting.value)) for setting in switches), *_properties(tool, argv)]
    named = {key: ", ".join(switch for found, switch in given if found == key) for key in ("off", "unsettled")}
    read = (*limits, *switches)
    if named["off"]:
        return ((), named["off"], ""), read, ""
    unsettled = f"whether the coverage check fails the build: {named['unsettled']}, not true or false"
    gates = gated_on((_gates(limit), f"{limit.key}: {limit.value}", _floored(limit.value)) for limit in limits)
    return gates, read, unsettled if named["unsettled"] else ""


def _properties(tool: str, argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """The `-D` properties in `argv` that switch `tool`'s check off, or may (see `_switch`), each with its key
    (`-Djacoco.skip` is `-Djacoco.skip=true`)."""
    for word in argv:
        found = _DEFINE.fullmatch(word)
        off = _PROPERTIES_OFF[tool].get(found[1]) if found else None
        if found and off and (key := _switch(off, "true" if found[2] is None else found[2].lower())):
            yield key, word


def _floored(value: object) -> object:
    """A limit's value as `floors` judges it: a maximum (of what is missed) gates whatever its number."""
    bound, _, given = str(value).partition(" ")
    return math.inf if bound.startswith("max") and number(given) is not None else value


def _gates(limit: Setting) -> Granularity:
    return Granularity.BRANCH if limit.key == "limit.BRANCH" else Granularity.LINE


__all__ = ["JACOCO", "KOVER", "gradle_limits", "limited", "pom_limits"]
