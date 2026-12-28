"""Every fixture compared with recorded snapshots: behaviour (`<fixture>.json`) and facts (`<fixture>.facts.json`).

Record a deliberate change with `UPDATE_SNAPSHOTS=1 python3 -m unittest tests.test_snapshots` and review the diff.
They are kept apart so a change in how facts are recorded shows with behaviour visibly unchanged.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from project_validator.about import about
from project_validator.about.discovery import discovery
from project_validator.facts.tools import known_tools
from project_validator.notes import notes_of
from project_validator.plugins import discover
from project_validator.questions.answers import answers
from project_validator.runner import run_checks
from tests.support import FIXTURES, make_context

SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("UPDATE_SNAPSHOTS") == "1"


def snapshots_of(fixture: Path) -> dict[str, dict[str, object]]:
    """A fixture's snapshot parts by file suffix: behaviour (`results`, `answers`) and facts (`facts`, `map`)."""
    context = make_context(fixture)
    reports = run_checks(discover().checks, context)
    behaviour: dict[str, object] = {
        "answers": answers(context),
        "results": {
            report.check.name: {
                "status": str(report.result.status),
                "message": report.result.message,
                "details": list(report.result.details),
            }
            for report in reports
        },
        "about": [detail.as_dict() for detail in about(context)],
        "notes": [note.as_dict() for note in notes_of(reports, discovery(context.facts))],
    }
    facts: dict[str, object] = {"facts": context.facts.as_dicts(), "map": context.structure.as_dict()}
    return {".json": behaviour, ".facts.json": facts}


def registry_snapshot() -> dict[str, object]:
    """What the validator says of its tools and checks, independent of any project (names, levels, hints, aliases)."""
    tools = sorted(
        (
            {
                "name": tool.name,
                "languages": sorted(tool.languages),
                "can": {aspect: dict(sorted(levels.items())) for aspect, levels in sorted(tool.can.items())},
                "reads": list(tool.reads),
                "required": sorted(tool.required),
            }
            for tool in known_tools()
        ),
        key=lambda tool: (str(tool["name"]), json.dumps(tool, sort_keys=True)),
    )
    checks = {
        check.name: {"description": check.description, "aliases": list(check.aliases)}
        for check in sorted(discover().checks, key=lambda check: check.name)
    }
    return {"checks": checks, "tools": tools}


def _render(snapshot: dict[str, object]) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True) + "\n"


class SnapshotTests(unittest.TestCase):
    def test_the_tools_and_checks_match_their_snapshot(self) -> None:
        path = SNAPSHOTS / "registry.json"
        actual = _render(registry_snapshot())
        if UPDATE:
            path.write_text(actual, encoding="utf-8")
        self.assertEqual(actual, path.read_text(encoding="utf-8"))

    def test_every_fixture_matches_its_snapshots(self) -> None:
        fixtures = sorted(path for path in FIXTURES.iterdir() if path.is_dir())
        self.assertTrue(fixtures)
        for fixture in fixtures:
            for suffix, snapshot in snapshots_of(fixture).items():
                with self.subTest(fixture=fixture.name, snapshot=suffix):
                    path = SNAPSHOTS / f"{fixture.name}{suffix}"
                    actual = _render(snapshot)
                    if UPDATE:
                        path.write_text(actual, encoding="utf-8")
                    self.assertEqual(actual, path.read_text(encoding="utf-8"))
