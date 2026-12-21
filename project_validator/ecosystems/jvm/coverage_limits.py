"""JaCoCo's and Kover's coverage limits in a build, as their settings (#919): a check (`jacoco:check`,
`jacocoTestCoverageVerification`, `koverVerify`) fails CI below one, and with none it fails nothing. A check switched
off (`haltOnFailure`, `failOnViolation`, `warningInsteadOfFailure`, `skip`, `-Djacoco.skip`) fails nothing either, and
a rule turned off has no limits.

A limit on branches gates branch coverage; one on anything else (instructions, lines, methods, classes) gates no finer
than lines (docs/rules.md section 2: enforced line or statement coverage warns).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from xml.etree.ElementTree import Element

from project_validator.facts import Facts, Setting
from project_validator.facts.coverage import Granularity, gated_settings
from project_validator.facts.settings import settings

JACOCO, KOVER = "JaCoCo", "Kover"

# Each tool's Maven plugin, its limit element, and the default of what the limit counts.
_POM = {
    "jacoco-maven-plugin": (JACOCO, "limit", "counter", ("minimum", "maximum"), "INSTRUCTION"),
    "kover-maven-plugin": (KOVER, "bound", "coverageUnits", ("minValue", "maxValue"), "LINE"),
}
# The Maven configuration, and the `-D` properties, that switch a tool's check off, with the value that does.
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
    switches = ((name, str(found.text).strip()) for name in _POM_OFF[artifact] for found in plugin.iter(name))
    off = (f"{name}: {value}" for name, value in switches if value == _POM_OFF[artifact][name])
    yield from settings(tool, path, (("off", switch) for switch in off))


def _bound(bound: str, value: str) -> str:
    """A minimum as its number; a maximum (of what is missed) as given, a gate whatever its value."""
    return value.strip() if bound.startswith("min") else f"{bound} {value.strip()}"


# JaCoCo: `limit { counter = 'BRANCH'; minimum = 0.8 }` (`"0.8".toBigDecimal()` in Kotlin).
_JACOCO_LIMIT = re.compile(r"\blimit\s*\{([^{}]*)\}")
_COUNTER = re.compile(r"\bcounter\s*=\s*(?:CounterType\.)?[\"']?(\w+)")
_MINIMUM = re.compile(r"\b(minimum|maximum)\s*=\s*[\"']?([\d.]+)")
# Kover: `minBound(80)`, `minBound(80, CoverageUnit.BRANCH)`, or `bound { minValue = 80; coverageUnits = ... }`.
_MIN_BOUND = re.compile(r"\b(minBound|maxBound)\s*\(\s*([\d.]+)(?:\s*,\s*(?:[\w.]*\.)?(\w+))?")
_KOVER_BOUND = re.compile(r"\bbound\s*\{([^{}]*)\}")
_VALUE = re.compile(r"\b(minValue|maxValue)\s*(?:=|\.set\s*\()\s*([\d.]+)")
_UNITS = re.compile(r"\b(?:coverageUnits|counter|metric)\s*(?:=|\.set\s*\()\s*(?:[\w.]*\.)?(\w+)")
# A check that does not fail the build: JaCoCo's `violationRules { isFailOnViolation = false }`, Kover's
# `verify { warningInsteadOfFailure = true }`.
_SET_FALSE, _SET_TRUE = (rf"\s*(?:=\s*{value}\b|\.set\s*\(\s*{value}\s*\))" for value in ("false", "true"))
_OFF = re.compile(rf"\b(?:(?:is)?[Ff]ailOnViolation{_SET_FALSE}|warningInsteadOfFailure{_SET_TRUE})")
# A rule, and what turns one off: JaCoCo's `isEnabled = false` (Groovy `enabled`), Kover's `disabled = true`.
_RULE = re.compile(r"\brule\s*(?:\([^()]*\))?\s*\{")
_RULE_OFF = re.compile(rf"\b(?:(?:isE|e)nabled{_SET_FALSE}|disabled{_SET_TRUE})")


def gradle_limits(path: str, text: str) -> Iterator[Setting]:
    """The limits in a Gradle script, regex-matched: JaCoCo's `limit` blocks and Kover's bounds, but for those in a
    rule turned off; and the switches that turn its check off."""
    off = _rules_off(text)
    for block in _outside(_JACOCO_LIMIT, text, off):
        counter = found[1] if (found := _COUNTER.search(block)) else "INSTRUCTION"
        yield from _matched(JACOCO, path, counter, _MINIMUM.findall(block))
    for bound in (match for match in _MIN_BOUND.finditer(text) if not _within(match.start(), off)):
        yield from _matched(KOVER, path, bound[3] or "LINE", [(bound[1], bound[2])])
    for block in _outside(_KOVER_BOUND, text, off):
        units = found[1] if (found := _UNITS.search(block)) else "LINE"
        yield from _matched(KOVER, path, units, _VALUE.findall(block))
    for switch in _OFF.finditer(text):
        tool = KOVER if switch[0].startswith("warning") else JACOCO
        yield from settings(tool, path, [("off", re.sub(r"\s+", " ", switch[0]))], heuristic=True)


def _rules_off(text: str) -> list[range]:
    """Where the rules turned off are in a Gradle script: from each such `rule {` to its closing brace."""
    spans = (range(rule.start(), _closing(text, rule.end())) for rule in _RULE.finditer(text))
    return [span for span in spans if _RULE_OFF.search(text, span.start, span.stop)]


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
    found = ((f"limit.{counter}", _bound(bound, value)) for bound, value in bounds)
    return settings(tool, path, found, heuristic=True)


def limited(
    tool: str, facts: Facts, argv: tuple[str, ...] = ()
) -> tuple[tuple[Granularity, ...], str, tuple[Setting, ...]]:
    """What the build's limits of `tool` gate (see `floors`), why low ones gate nothing, and the limits read; nothing
    when the build or the command (`argv`) switches the check off, named as why."""
    found = facts.where(Setting, tool=tool)
    limits = tuple(setting for setting in found if setting.key.startswith("limit."))
    off = [setting for setting in found if setting.key == "off"]
    if switches := [str(setting.value) for setting in off] + list(_properties_off(tool, argv)):
        return (), ", ".join(switches), (*limits, *off)
    return (*gated_settings((_gates(limit), limit) for limit in limits), limits)


def _properties_off(tool: str, argv: tuple[str, ...]) -> Iterator[str]:
    """The `-D` properties in `argv` that switch `tool`'s check off (`-Djacoco.skip` is `-Djacoco.skip=true`)."""
    for word in argv:
        if (found := _DEFINE.fullmatch(word)) and _PROPERTIES_OFF[tool].get(found[1]) == (
            "true" if found[2] is None else found[2].lower()
        ):
            yield word


def _gates(limit: Setting) -> Granularity:
    return Granularity.BRANCH if limit.key == "limit.BRANCH" else Granularity.LINE


__all__ = ["JACOCO", "KOVER", "gradle_limits", "limited", "pom_limits"]
