"""The site's Checks page (upstream #551 L1, D2): a section per check, with its anchor, from docs/checks.md and the
registry; and the addresses the reports link it and the ecosystem pages by."""

from __future__ import annotations

import unittest
from pathlib import Path

from project_validator import checks_page
from project_validator.addresses import SITE, checks_url, ecosystem_url, loss_id
from project_validator.core import Context, Result, check
from project_validator.ecosystems import page_of
from project_validator.explanations import Explanation
from project_validator.plugins import discover

ROOT = Path(__file__).parent.parent
SOURCE = (ROOT / "docs" / "checks.md").read_text(encoding="utf-8")


@check(name="has-notes", description="The project has notes.")
def _notes(context: Context) -> Result:
    return Result.passed("ok")  # pragma: no cover - never run, only explained


class AddressTests(unittest.TestCase):
    def test_a_check_is_addressed_on_the_checks_page_by_its_id(self) -> None:
        self.assertEqual(checks_url("coverage"), f"{SITE}docs/checks.html#check-coverage")

    def test_an_ecosystem_page_is_addressed_by_its_profile_and_a_check_by_its_heading(self) -> None:
        self.assertEqual(ecosystem_url("cpp"), f"{SITE}docs/ecosystems/cpp.html")
        self.assertEqual(ecosystem_url("cpp", "coverage"), f"{SITE}docs/ecosystems/cpp.html#coverage")

    def test_a_cause_of_lost_points_has_an_id(self) -> None:
        self.assertEqual(loss_id("turned-off"), "loss-turned-off")

    def test_a_language_format_or_ecosystem_names_its_profile(self) -> None:
        self.assertEqual([page_of(name) for name in ("C++", "JSON", ".NET", "Nim")], ["cpp", "data", "dotnet", None])


class ChecksPageTests(unittest.TestCase):
    def test_each_check_has_a_section_with_its_anchor_by_category(self) -> None:
        page = checks_page.render(SOURCE, discover().checks)
        for found in discover().checks:
            self.assertEqual(page.count(f"### `{found.name}` {{: #check-{found.name} }}"), 1, found.name)
        self.assertNotIn("| Check | Passes when |", page)
        self.assertLess(page.index("## Build\n"), page.index("## Tests\n"))
        self.assertIn("## How CI is read", page)

    def test_a_section_says_when_the_check_passes_why_how_it_is_scored_and_what_each_ecosystem_accepts(self) -> None:
        page = checks_page.render(SOURCE, discover().checks)
        section = page[page.index("### `coverage`") : page.index("### `fuzz-testing`")]
        self.assertIn("**Passes when** A coverage tool CI runs measures branch coverage", section)
        self.assertIn("**Why it matters.** Coverage shows", section)
        self.assertIn("Category: Tests. Priority: each slot weighs", section)
        self.assertIn("- [C++](ecosystems/cpp.md#coverage): gcovr", section)

    def test_a_check_of_every_project_says_so(self) -> None:
        page = checks_page.render(SOURCE, discover().checks)
        section = page[page.index("### `license`") :]
        self.assertIn("It applies to every project", section[: section.index("\n### ")])

    def test_a_plugin_s_check_without_a_row_or_a_reason_is_in_a_category_of_its_own(self) -> None:
        page = checks_page.render(SOURCE, (*discover().checks, _notes))
        section = page[page.index("## Other\n") :]
        self.assertIn("### `has-notes`", section)
        self.assertNotIn("Passes when", section[: section.index("## How CI is read")])
        self.assertIn("It looks for: The project has notes.\n", section)

    def test_a_plugin_s_ecosystem_has_no_page_to_link(self) -> None:
        explained = Explanation(
            name="coverage",
            description="d",
            why="",
            category="Tests",
            priority=1.0,
            applies_to=("Crystal", "C++"),
            tools={"C++": ("gcovr",)},
        )
        lines = checks_page.section(explained, "")
        self.assertIn("- Crystal", lines)
        self.assertIn("- [C++](ecosystems/cpp.md#coverage): gcovr", lines)
        self.assertFalse([line for line in lines if "Why it matters" in line or "Passes when" in line])
