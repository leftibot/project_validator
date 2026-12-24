"""Rules wrong for test code (docs/rules.md section 7, #558): `policy/test_idioms.toml` lists them per tool. Switched
off only for test paths, in configuration or inline, they are no suppression: no reason needed, no strength lost.
"""

from __future__ import annotations

from functools import cache
from pathlib import PurePosixPath

from project_validator import policy_tables
from project_validator.facts import Facts
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.suppressions import FILE, Disabled
from project_validator.facts.testing import TestFile
from project_validator.facts.tools import known_tools, owner


@cache
def listed(tool: str) -> frozenset[str]:
    """`tool`'s rules wrong for test code (`rules_of` borrows another tool's)."""
    table = policy_tables.load("test_idioms")
    entry = table.get(tool, {})
    return frozenset((*table.get(entry.get("rules_of", ""), {}).get("rules", ()), *entry.get("rules", ())))


class TestCode:
    """Which of the project's files are tests (docs/rules.md section 3): in a test folder or unit, or a test file by
    name or framework."""

    def __init__(self, facts: Facts) -> None:
        units = {unit.directory: unit.role for unit in facts.of(Unit)}
        roots = tuple(units)
        tests = {test.origin.path: test.language for test in facts.of(TestFile)}
        self.files = {**tests, **{source.path: source.language for source in facts.of(SourceFile)}}
        self.tests = frozenset(tests).union(
            source.path
            for source in facts.of(SourceFile)
            if source.role == "test" or units.get(owner(str(PurePosixPath(source.path).parent), roots)) == "test"
        )
        self.languages = {tool.name: tool.languages for tool in known_tools()}

    def free(self, disabled: Disabled) -> bool:
        """Whether `disabled` is a listed rule switched off only for test files: its glob matches some of the tool's
        files, and only tests."""
        if disabled.scope != FILE or not disabled.glob or disabled.diagnostic not in listed(disabled.tool):
            return False
        languages = self.languages.get(disabled.tool)
        matched = [
            path
            for path, language in self.files.items()
            if (languages is None or language in languages) and disabled.covers(path)
        ]
        return bool(matched) and self.tests.issuperset(matched)

    def counted(self, tool: str, path: str, rules: tuple[str, ...]) -> tuple[str, ...]:
        """The `rules` a suppression in `path` switches off that count: all but the listed ones in a test file. One
        naming no rule counts whole."""
        if path not in self.tests or not rules:
            return rules
        return tuple(rule for rule in rules if rule not in listed(tool))


__all__ = ["TestCode", "listed"]
