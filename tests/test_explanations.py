"""Every check explains why it matters; `--explain CHECK` prints that, what it looks for and its tools per language."""

from __future__ import annotations

import unittest
from dataclasses import replace

from project_validator.cli import EXIT_SUCCESS, EXIT_USAGE
from project_validator.explanations import CATEGORIES, WHY, Explanation, category, explain
from project_validator.plugins import discover
from tests.test_cli import run_cli


class ExplanationTests(unittest.TestCase):
    def test_every_built_in_check_says_why_it_matters(self) -> None:
        self.assertEqual(set(WHY), {found.name for found in discover().checks})

    def test_every_check_is_in_a_known_category(self) -> None:
        for name, reason in WHY.items():
            with self.subTest(check=name):
                self.assertIn(reason.category, CATEGORIES)
                self.assertTrue(reason.why.endswith("."))

    def test_a_plugin_check_without_an_explanation_is_in_other(self) -> None:
        self.assertEqual(category("plugin-check"), "Other")

    def test_an_explanation_names_the_tools_recognised_per_language(self) -> None:
        checks = discover().checks
        found = explain(next(c for c in checks if c.name == "static-analysis"), checks)
        self.assertIn("clang-tidy", found.tools["C++"])
        self.assertIn("clang-tidy", found.tools["C"])
        self.assertEqual(found.priority, 2.0)
        self.assertEqual(found.category, "Analysis")

    def test_a_check_of_the_repository_applies_to_every_project(self) -> None:
        checks = discover().checks
        lines = explain(next(c for c in checks if c.name == "ci-present"), checks).lines()
        self.assertIn("Applies to: every project.", lines)

    def test_a_finding_says_it_only_takes_points_away(self) -> None:
        checks = discover().checks
        lines = "\n".join(explain(next(c for c in checks if c.name == "data-wellformed"), checks).lines())
        self.assertIn("the share of its items with a defect takes points away, but finding none earns nothing", lines)
        self.assertNotIn("reported but not scored", lines)

    def test_a_check_no_table_knows_has_no_rationale_and_no_tools(self) -> None:
        checks = discover().checks
        unknown = replace(next(c for c in checks if c.name == "ci-present"), name="no-such-check")
        found = explain(unknown, checks)
        self.assertEqual((found.why, found.category, found.tools), ("", "Other", {}))

    def test_a_check_without_a_rationale_says_what_it_looks_for_only(self) -> None:
        found = Explanation(
            name="x", description="looks", why="", category="Other", priority=1.0, applies_to=(), tools={}
        )
        self.assertEqual(found.lines()[:3], ["x", "", "What it looks for: looks"])
        self.assertNotIn("Why it matters", "\n".join(found.lines()))
        self.assertIn("Category: Other. Priority: each slot weighs 1.", found.lines())


class ExplainOptionTests(unittest.TestCase):
    def test_explain_prints_what_why_and_the_tools(self) -> None:
        code, output, _ = run_cli("--explain", "fuzz-testing")
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertTrue(output.startswith("fuzz-testing\n"))
        self.assertIn("Why it matters: Fuzzers find", output)
        self.assertIn("Tools recognised:", output)
        self.assertIn("  Rust: cargo-fuzz", output)

    def test_an_old_name_is_explained_too(self) -> None:
        self.assertTrue(run_cli("--explain", "cxx-extensions")[1].startswith("compiler-extensions\n"))

    def test_an_unknown_check_is_a_usage_error(self) -> None:
        code, _, errors = run_cli("--explain", "nonsense")
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("unknown check: nonsense", errors)


if __name__ == "__main__":
    unittest.main()
