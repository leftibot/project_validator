"""prettier, the formatter for JavaScript, JSON, YAML, Markdown and more; profiles add it via `prettier_tool`.

The JavaScript profile reads its configuration; prettier has a default formatting.
"""

from __future__ import annotations

from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.tools import Tool, defined_by
from emptyproof.tools.ignore_files import ignore_file, ignored_by

# Files `.prettierignore` excludes; `*` leaves prettier nothing to format (upstream #477).
PRETTIER_IGNORE_FILE = ignore_file(".prettierignore", ".prettierignore", "prettier ignores")
PRETTIER_IGNORED_ANYWHERE, PRETTIER_IGNORED_HERE = ignored_by("prettier ignores", ("prettier",))


def prettier_tool(languages: frozenset[str]) -> Tool:
    """prettier as the formatter of `languages`."""
    return format_tool(
        name="prettier",
        languages=languages,
        can={Enforcement.CHECK: "prettier --check .", Enforcement.APPLY: "prettier --write ."},
        formats=flagged(("prettier",), checks=("--check", "-c", "--list-different", "-l"), applies=("--write", "-w")),
        style=defined_by(files=("prettier",), settings=("prettier",)),
        reads=("prettier", "package.json prettier"),
    )
