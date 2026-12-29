"""Changelog fragments (upstream #540): one file per change in `changelog.d/`, assembled into CHANGELOG.md."""

from __future__ import annotations

import contextlib
import io
import unittest
from pathlib import Path
from unittest import mock

from tests import changelog
from tests.support import commit_all, git_at, temp_project

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = "# Changelog\n\nIntro.\n\n## 0.1.0\n\nThe first release.\n\n- First.\n"


def _fragments(**bullets: str) -> dict[str, str]:
    return {f"changelog.d/{name}.md": text for name, text in bullets.items()}


class FragmentTests(unittest.TestCase):
    def test_fragments_are_the_markdown_files_by_name_without_the_readme(self) -> None:
        files = {
            **_fragments(b="- B.\n", a="- A.\n"),
            "changelog.d/README.md": "# Fragments\n",
            "changelog.d/x.txt": "",
        }
        with temp_project(files) as root:
            self.assertEqual([path.name for path in changelog.fragments(root / "changelog.d")], ["a.md", "b.md"])

    def test_a_missing_folder_holds_no_fragments(self) -> None:
        with temp_project({}) as root:
            self.assertEqual(changelog.fragments(root / "changelog.d"), [])

    def test_a_fragment_is_one_bullet_with_its_lines_indented(self) -> None:
        with temp_project(_fragments(a="\n- A long\n  bullet.\n\n")) as root:
            self.assertEqual(changelog.bullet(root / "changelog.d" / "a.md"), "- A long\n  bullet.")

    def test_a_fragment_that_is_not_one_bullet_is_refused_by_name(self) -> None:
        for text in ("", "Prose.\n", "- One.\n- Two.\n", "- One.\n\n  More.\n", "- One.\nnot indented\n"):
            with (
                self.subTest(text=text),
                temp_project(_fragments(bad=text)) as root,
                self.assertRaisesRegex(changelog.FragmentError, r"^changelog\.d/bad\.md is not one bullet"),
            ):
                changelog.bullet(root / "changelog.d" / "bad.md")

    def test_every_fragment_of_this_repository_is_one_bullet(self) -> None:
        for path in changelog.fragments(ROOT / "changelog.d"):
            with self.subTest(path=path.name):
                changelog.bullet(path)


class AssembleTests(unittest.TestCase):
    def test_bullets_end_the_versions_section_in_order(self) -> None:
        text = CHANGELOG + "\n## 0.0.1\n\n- Old.\n"
        self.assertEqual(
            changelog.assemble(text, "0.1.0", ["- A.", "- B."]),
            CHANGELOG + "- A.\n- B.\n\n## 0.0.1\n\n- Old.\n",
        )

    def test_a_section_that_ends_in_prose_gets_its_bullets_after_a_blank_line(self) -> None:
        self.assertEqual(
            changelog.assemble("## 0.1.0\n\nThe first release.\n", "0.1.0", ["- A."]),
            "## 0.1.0\n\nThe first release.\n\n- A.\n",
        )

    def test_a_new_version_gets_its_section_above_the_last_release(self) -> None:
        self.assertEqual(
            changelog.assemble(CHANGELOG, "0.2.0", ["- A."]),
            "# Changelog\n\nIntro.\n\n## 0.2.0\n\n- A.\n\n## 0.1.0\n\nThe first release.\n\n- First.\n",
        )

    def test_the_first_version_gets_its_section_at_the_end(self) -> None:
        self.assertEqual(changelog.assemble("# Changelog\n", "0.1.0", ["- A."]), "# Changelog\n\n## 0.1.0\n\n- A.\n")

    def test_no_bullets_change_nothing(self) -> None:
        self.assertEqual(changelog.assemble(CHANGELOG, "0.2.0", []), CHANGELOG)


class AssembleCommandTests(unittest.TestCase):
    def test_the_fragments_join_the_changelog_by_file_name_and_are_deleted(self) -> None:
        files = {"CHANGELOG.md": CHANGELOG, "changelog.d/README.md": "# Fragments\n", **_fragments(b="- B.", a="- A.")}
        with temp_project(files) as root:
            self.assertEqual(_main(root, "assemble", "0.1.0"), (0, ""))
            self.assertEqual((root / "CHANGELOG.md").read_text(encoding="utf-8"), CHANGELOG + "- A.\n- B.\n")
            self.assertEqual(sorted(path.name for path in (root / "changelog.d").iterdir()), ["README.md"])

    def test_an_empty_folder_changes_nothing(self) -> None:
        with temp_project({"CHANGELOG.md": CHANGELOG, "changelog.d/README.md": "# Fragments\n"}) as root:
            self.assertEqual(_main(root, "assemble", "0.2.0"), (0, ""))
            self.assertEqual((root / "CHANGELOG.md").read_text(encoding="utf-8"), CHANGELOG)

    def test_a_malformed_fragment_changes_nothing_and_says_which(self) -> None:
        with temp_project({"CHANGELOG.md": CHANGELOG, **_fragments(a="- A.", b="Prose.")}) as root:
            code, error = _main(root, "assemble", "0.1.0")
            self.assertEqual(code, 1)
            self.assertIn("changelog.d/b.md is not one bullet", error)
            self.assertEqual((root / "CHANGELOG.md").read_text(encoding="utf-8"), CHANGELOG)
            self.assertTrue((root / "changelog.d" / "a.md").exists())


class NeedsFragmentTests(unittest.TestCase):
    def test_a_change_to_the_package_needs_a_new_fragment(self) -> None:
        self.assertIsNotNone(changelog.missing_fragment("M\temptyproof/core.py\nA\ttests/test_core.py\n"))

    def test_a_new_fragment_or_a_change_outside_the_package_needs_nothing(self) -> None:
        for diff in (
            "M\temptyproof/core.py\nA\tchangelog.d/core.md\n",
            "R100\temptyproof/a.py\temptyproof/b.py\nR090\tchangelog.d/x.md\tchangelog.d/y.md\n",
            "M\tREADME.md\nM\ttests/test_core.py\n",
            "",
        ):
            with self.subTest(diff=diff):
                self.assertIsNone(changelog.missing_fragment(diff))

    def test_the_readme_an_edited_fragment_or_another_file_is_no_new_fragment(self) -> None:
        for fragment in ("A\tchangelog.d/README.md", "M\tchangelog.d/old.md", "A\tchangelog.d/notes.txt"):
            with self.subTest(fragment=fragment):
                self.assertIsNotNone(changelog.missing_fragment(f"M\temptyproof/core.py\n{fragment}\n"))


class CheckCommandTests(unittest.TestCase):
    def test_a_branch_is_checked_against_its_base(self) -> None:
        with temp_project({"emptyproof/core.py": "A = 1\n"}) as root:
            git_at(root, "init", "-q", "-b", "main")
            commit_all(root)
            (root / "emptyproof" / "core.py").write_text("A = 2\n", encoding="utf-8")
            commit_all(root)
            code, error = _main(root, "check", "main~1")
            self.assertEqual(code, 1)
            self.assertIn("changes emptyproof/ but adds no fragment to changelog.d/", error)
            (root / "changelog.d").mkdir()
            (root / "changelog.d" / "core.md").write_text("- A is 2.\n", encoding="utf-8")
            commit_all(root)
            self.assertEqual(_main(root, "check", "main~2"), (0, ""))

    def test_a_diff_that_cannot_be_computed_fails(self) -> None:
        with temp_project({}) as root:
            git_at(root, "init", "-q")
            code, error = _main(root, "check", "origin/main")
            self.assertEqual(code, 1)
            self.assertIn("cannot compare this branch with origin/main", error)


def _main(root: Path, *arguments: str) -> tuple[int, str]:
    stderr = io.StringIO()
    with mock.patch.object(changelog, "ROOT", root), contextlib.redirect_stderr(stderr):
        code = changelog.main(list(arguments))
    return code, stderr.getvalue()
