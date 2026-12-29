"""JavaScript's mutation testing tool: StrykerJS, configured in `stryker.config.*` or `stryker.conf.*` (or a dotted
name), whose `thresholds.break` fails a run below a mutation score. `// Stryker disable` is a suppression
(docs/rules.md section 7)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from emptyproof.ecosystems.javascript import JS_LANGUAGES
from emptyproof.facts import Command, Fact, resolved
from emptyproof.facts.arguments import positional, starts_with
from emptyproof.facts.expansion import joined
from emptyproof.facts.mutation import STRYKER_DISABLE, incremental_when, mutation_tool
from emptyproof.facts.settings import SettingsReader, json_settings, settings
from emptyproof.facts.suppressions import Marker
from emptyproof.facts.tools import defined_by

_CONFIG_FILES = tuple(
    f"{dot}stryker.{name}.{suffix}"
    for dot in ("", ".")
    for name in ("config", "conf")
    for suffix in ("json", "js", "mjs", "cjs")
)
# `thresholds: { …, break: 80 }` in a JavaScript configuration (literal numbers and null only).
_BREAK = re.compile(r"\bthresholds\s*:\s*\{[^}]*?[\"']?\bbreak[\"']?\s*:\s*(null|[\d.]+)")


def _read_stryker(path: str, text: str) -> Iterable[Fact]:
    if path.endswith(".json"):
        return json_settings("StrykerJS", path, text)
    found = _BREAK.search(text)
    value = None if found is None or found[1] == "null" else found[1]
    return () if found is None else settings("StrykerJS", path, [("thresholds.break", value)], heuristic=True)


def _named(command: Command) -> list[str]:
    """The configuration file `stryker run <file>` names."""
    argv = resolved(command)
    if starts_with(argv, ("stryker", "run")) is None:
        return []
    words, _ = positional(argv[1:])
    return [joined(command.directory, word) for word in words[:1]]


STRYKER_SETTINGS = SettingsReader(name="StrykerJS", files=_CONFIG_FILES, read=_read_stryker, named_by=_named)

STRYKER_JS = mutation_tool(
    name="StrykerJS",
    languages=JS_LANGUAGES,
    how="stryker run",
    # The profile expands `npx stryker run` and package scripts to `stryker run`.
    runs=incremental_when("stryker", "run", options=("--incremental",)),
    defined=defined_by(files=(STRYKER_SETTINGS.name,)),
    incremental_how="stryker run --incremental",
)
STRYKER_JS_DISABLE = Marker(tool="StrykerJS", languages=JS_LANGUAGES, pattern=STRYKER_DISABLE)
