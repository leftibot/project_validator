"""The site's Checks page (upstream #551 L1, D2): per check, what it looks for, when it passes, why, how it scores.

Each check has an anchor (`check_id`) that reports link to (`addresses.checks_url`). The page is `docs/checks.md`
with its table of checks replaced by a section per check, by category, from the registry and
`explanations.explain`; each ecosystem links to its page's fix for the check.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from emptyproof.addresses import check_id, key
from emptyproof.core import Check
from emptyproof.ecosystems import page_of
from emptyproof.explanations import CATEGORIES, Explanation, explain

# The source's table of every check: heading, table head, then a row per check.
_ROW = re.compile(r"^\| `(?P<check>[a-z0-9-]+)` \| (?P<passes>.*) \|$", re.MULTILINE)
_TABLE = re.compile(r"^## Every check\n\n\| Check \| Passes when \|\n\| --- \| --- \|\n(?:\|.*\|\n)*", re.MULTILINE)


def passes_when(source: str) -> dict[str, str]:
    """When each check passes, by name, from the source's table."""
    return {found["check"]: found["passes"] for found in _ROW.finditer(source)}


def _ecosystem(label: str, check: str, tools: Sequence[str]) -> str:
    page = page_of(label)
    name = f"[{label}](ecosystems/{page}.md#{key(check)})" if page else label
    return f"- {name}: {', '.join(tools)}" if tools else f"- {name}"


def section(explained: Explanation, passes: str) -> list[str]:
    """A check's section: its heading (with its anchor), when it passes, why, how it is scored, and its ecosystems."""
    lines = [f"### `{explained.name}` {{: #{check_id(explained.name)} }}", ""]
    lines += [f"**Passes when** {passes}", ""] if passes else []
    lines += [f"**Why it matters.** {explained.why}", ""] if explained.why else []
    lines += [f"{explained.scoring} It looks for: {explained.description.rstrip('.')}.", ""]
    if not explained.applies_to:
        return [*lines, "It applies to every project, whatever its languages.", ""]
    lines += ["What each ecosystem accepts, as its page says (the tools it recognises, and how to put one in place):"]
    lines.append("")
    lines += [_ecosystem(label, explained.name, explained.tools.get(label, ())) for label in explained.applies_to]
    return [*lines, ""]


def _by_category(checks: Sequence[Check]) -> list[tuple[str, list[Explanation]]]:
    every = tuple(checks)
    explained = [explain(found, every) for found in checks]
    order = [*CATEGORIES, *sorted({each.category for each in explained} - set(CATEGORIES))]
    grouped = [(name, [each for each in explained if each.category == name]) for name in order]
    return [(name, each) for name, each in grouped if each]


def render(source: str, checks: Sequence[Check]) -> str:
    """The Checks page: the source with its table of every check replaced by a section per check, by category."""
    passes = passes_when(source)
    lines: list[str] = []
    for category, explained in _by_category(checks):
        lines += [f"## {category}", ""]
        for each in sorted(explained, key=lambda found: found.name):
            lines += section(each, passes.get(each.name, ""))
    return _TABLE.sub(lambda _: "\n".join(lines), source, count=1)


__all__ = ["passes_when", "render", "section"]
