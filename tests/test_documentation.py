"""The Checks page documents every check, and each built-in ecosystem's page every check that applies to it."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from project_validator.core import CAUSES
from project_validator.ecosystems import PROFILES, applies_to, isolated_registry, registered
from project_validator.plugins import discover
from tests.support import temp_project

ROOT = Path(__file__).parent.parent
CHECKS = ROOT / "docs" / "checks.md"
PLUGINS = ROOT / "docs" / "plugins.md"
ECOSYSTEM_PAGES = ROOT / "docs" / "ecosystems"
CHECK_ROW = re.compile(r"^\| `(?P<check>[a-z0-9-]+)` \|", re.MULTILINE)
CHECK_HEADING = re.compile(r"^## `(?P<check>[a-z0-9-]+)`$", re.MULTILINE)
# A `*.py` or `*.toml` file, or a path under `project_validator/`, not inside a URL.
NAMED_PATH = re.compile(r"(?<![\w./:-])((?:[\w.-]+/)*[\w.-]+\.(?:py|toml)|project_validator/[\w./-]*[\w/])(?![\w/])")
# Paths the docs name in a user's project, or tools' names: not this repository's files.
USER_FACING = frozenset({"scripts/release.py", "check.py", ".project_validator.toml", "coverage.py", "conf.py"})


def _checks_section() -> str:
    text = CHECKS.read_text(encoding="utf-8")
    start = text.index("\n## Every check\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end >= 0 else None]


class ChecksPageTests(unittest.TestCase):
    def test_every_check_is_documented_once(self) -> None:
        rows = [row["check"] for row in CHECK_ROW.finditer(_checks_section())]
        self.assertEqual(sorted(rows), sorted(found.name for found in discover().checks))

    def test_every_cause_is_named(self) -> None:
        """Each row of `policy/causes.toml`, where the checks page lists the causes each check lands on (#931)."""
        section = (ROOT / "docs" / "checks.md").read_text().split("## Causes")[1].split("\n## ")[0]
        self.assertEqual([name for name in CAUSES if f"`{name}`" not in section], [])


class NamedPathTests(unittest.TestCase):
    def test_every_path_the_docs_name_exists(self) -> None:
        """Paths are this repository's (`tests/...`) or the package's (`policy/score.toml`); patterns are skipped."""
        for doc in sorted([*(ROOT / "docs").glob("*.md"), ROOT / "README.md"]):
            named = {
                found for found in NAMED_PATH.findall(doc.read_text(encoding="utf-8")) if not set(found) & set("*<>")
            }
            missing = {
                path
                for path in named - USER_FACING
                if not any((ROOT / base / path).exists() for base in ("", "project_validator"))
            }
            with self.subTest(doc=doc.name):
                self.assertEqual(missing, set())


class EcosystemPageTests(unittest.TestCase):
    def test_every_built_in_ecosystem_has_a_page_named_after_its_profile(self) -> None:
        pages = {page.stem for page in ECOSYSTEM_PAGES.glob("*.md")}
        self.assertEqual(pages, set(PROFILES))

    def test_a_page_documents_each_check_that_applies_to_its_ecosystem(self) -> None:
        checks = discover().checks
        for name, ecosystem in PROFILES.items():
            with self.subTest(ecosystem=ecosystem.label):
                text = (ECOSYSTEM_PAGES / f"{name}.md").read_text(encoding="utf-8")
                headings = [heading["check"] for heading in CHECK_HEADING.finditer(text)]
                self.assertEqual(len(headings), len(set(headings)))
                applying = {found.name for found in checks if ecosystem.label in applies_to(found)}
                self.assertLessEqual(applying, set(headings))
                # Checks for every project may say what the ecosystem adds (its license field, its lints).
                self.assertLessEqual(set(headings), {found.name for found in checks})
                self.assertTrue(text.startswith(f"# {ecosystem.label}\n"))


class PluginExampleTests(unittest.TestCase):
    def test_the_ecosystem_plugin_example_works(self) -> None:
        text = PLUGINS.read_text(encoding="utf-8")
        section = text[text.index("## Adding an ecosystem") :]
        start = section.index("```python\n") + len("```python\n")
        example = section[start : section.index("\n```", start)]
        with isolated_registry(), temp_project({"crystal.py": example}) as directory:
            plugins = discover([directory])
            self.assertEqual(registered()[-1].label, "Crystal")
            formatting = next(found for found in plugins.checks if found.name == "code-formatting")
            self.assertIn("Crystal", applies_to(formatting))
