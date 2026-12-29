"""The JVM's mutation testing tool: PIT, run by its Maven goal or Gradle task, or by a build wiring it in. Its
thresholds (`mutationThreshold`, ...) are read from the `pitest-maven` plugin's configuration and the Gradle `pitest`
block, and so are the methods and classes it keeps from mutation (`excludedMethods`, `excludedClasses`), which are
suppressions (docs/rules.md section 7)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from xml.etree.ElementTree import Element

from emptyproof.ecosystems.jvm import JVM_LANGUAGES, Wiring, build_steps, plugin_definition, plugin_run
from emptyproof.facts import Command, Facts, Setting, resolved
from emptyproof.facts.arguments import has_option
from emptyproof.facts.mutation import gate_table, mutated, mutation_tool
from emptyproof.facts.settings import matched_settings, settings
from emptyproof.facts.suppressions import FILE, Disabler, listed
from emptyproof.facts.tools import Run

_WIRING = Wiring(
    report=re.compile(r"(?:org\.pitest:)?pitest(?:-maven)?(?::[^:]+)?:(?:scmM|m)utationCoverage|pitest"),
    maven_plugin="pitest-maven",
    bound_goal=re.compile(r"(?:scmM|m)utationCoverage"),
    # The plugin does not attach `pitest` to `check`; a project's own link is recognised.
    gradle_plugin=None,
)
_INCREMENTAL_STEP = re.compile(r".*(?:scmMutationCoverage|withHistory)")


def _incremental(command: Command) -> bool:
    """`scmMutationCoverage` mutates changed code only; `-DwithHistory` skips mutants with unchanged code and tests."""
    _kind, steps = build_steps(command) or ("", [])
    argv = resolved(command)
    return any(_INCREMENTAL_STEP.fullmatch(step) for step in steps) or has_option(argv, "-DwithHistory")


def _pit(command: Command, facts: Facts) -> Run | None:
    return plugin_run(_WIRING, lambda read: mutated(incremental=_incremental(command), read=read))(command, facts)


def _thresholds() -> tuple[str, ...]:
    """The settings that fail PIT on survivors (`policy/mutation.toml`)."""
    return tuple(name for name in gate_table("PIT").get("gates", {}) if not name.startswith("-"))


# The settings that keep code from mutation.
EXCLUSIONS = ("excludedMethods", "excludedClasses")


def pom_thresholds(path: str, plugin: Element) -> Iterator[Setting]:
    """PIT's thresholds and exclusions in a POM's `pitest-maven` plugin configuration, as PIT settings (the Maven
    reader reads it)."""
    if (plugin.findtext("artifactId") or "").strip() != "pitest-maven":
        return
    found = ((name, plugin.findtext(f"configuration/{name}")) for name in _thresholds())
    yield from settings("PIT", path, ((name, value.strip()) for name, value in found if value is not None))
    for name in EXCLUSIONS:
        values = tuple(text.strip() for item in plugin.findall(f"configuration/{name}/*") if (text := item.text))
        yield from settings("PIT", path, ((name, values),) if values else ())


# A Gradle list of exclusions: `excludedMethods = ['toString']`, `.set(listOf("toString"))`.
_GRADLE_LIST = r"\b{name}\b\s*(?:=|\.set\s*\(|\.addAll\s*\()\s*(?:\[|(?:listOf|setOf)\s*\()([^\])]*)"
_QUOTED = re.compile(r"""["']([^"'\n]+)["']""")


def gradle_thresholds(path: str, text: str) -> Iterator[Setting]:
    """PIT's thresholds (`mutationThreshold = 80`, or `.set(80)`) and exclusions in a Gradle script, as PIT
    settings."""
    gradle = {name: (re.compile(rf"\b{name}\b\s*(?:=|\.set\s*\()\s*([^\s)]+)"), None) for name in _thresholds()}
    yield from matched_settings("PIT", path, text, gradle)
    for name in EXCLUSIONS:
        for found in re.finditer(_GRADLE_LIST.format(name=name), text):
            values = tuple(_QUOTED.findall(found[1]))
            yield from settings("PIT", path, ((name, values),) if values else (), heuristic=True)


def _excluded(setting: Setting) -> Iterator[tuple[str, ...]]:
    """Each method or class pattern PIT keeps from mutation."""
    if setting.key in EXCLUSIONS:
        yield from ((pattern, FILE) for pattern in listed(setting.value))


PIT_EXCLUDED = Disabler(tool="PIT", settings="PIT", disabled=_excluded)


PIT = mutation_tool(
    name="PIT",
    languages=JVM_LANGUAGES,
    how="pitest:mutationCoverage or the pitest Gradle task",
    runs=_pit,
    reads=("Maven", "Gradle"),
    defined=plugin_definition("pitest-maven", "info.solidsoft.pitest"),
    incremental_how="pitest:scmMutationCoverage",
)
