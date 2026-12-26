"""The wording every message and view shares: counted nouns, and folders named the same way everywhere."""

from __future__ import annotations

import unittest

from project_validator.words import counted, every, folder, plain, share, thousands, together


class CountedTests(unittest.TestCase):
    def test_one_is_singular_and_every_other_count_plural(self) -> None:
        self.assertEqual([counted(n, "file") for n in (0, 1, 2)], ["0 files", "1 file", "2 files"])

    def test_an_irregular_plural_is_given(self) -> None:
        self.assertEqual(counted(3, "directory", "directories"), "3 directories")


class ThousandsTests(unittest.TestCase):
    def test_a_large_count_is_grouped_and_one_is_singular(self) -> None:
        self.assertEqual([thousands(n, "fact") for n in (1, 2, 1500)], ["1 fact", "2 facts", "1,500 facts"])

    def test_an_irregular_plural_is_given(self) -> None:
        self.assertEqual(thousands(2000, "entry", "entries"), "2,000 entries")


class EveryTests(unittest.TestCase):
    def test_all_is_said_only_of_two_or_more(self) -> None:
        self.assertEqual([every(n, "script") for n in (1, 2)], ["1 script", "all 2 scripts"])

    def test_an_irregular_plural_is_given(self) -> None:
        self.assertEqual(every(2, "OS", "OSes"), "all 2 OSes")


class ShareTests(unittest.TestCase):
    def test_a_part_is_said_of_the_counted_whole(self) -> None:
        self.assertEqual([share(n, 3, "file") for n in (1, 3)], ["1 of 3 files", "3 of 3 files"])

    def test_one_of_one_is_just_the_one(self) -> None:
        self.assertEqual((share(1, 1, "file"), share(0, 1, "gate")), ("1 file", "0 of 1 gate"))

    def test_an_irregular_plural_is_given(self) -> None:
        self.assertEqual(share(1, 2, "OS", "OSes"), "1 of 2 OSes")


class FolderTests(unittest.TestCase):
    def test_the_root_is_named_and_a_folder_ends_in_a_slash(self) -> None:
        self.assertEqual((folder("."), folder("src/app")), ("the root", "src/app/"))

    def test_a_unit_is_named_without_the_slash(self) -> None:
        self.assertEqual((folder(".", slash=False), folder("tools", slash=False)), ("the root", "tools"))


class PlainTests(unittest.TestCase):
    """Markdown `code` marks removed for plain text (upstream #549); an unpaired mark stays."""

    def test_code_marks_are_dropped(self) -> None:
        self.assertEqual(plain("no `|| true` or `continue-on-error`"), "no || true or continue-on-error")

    def test_a_lone_backtick_is_kept(self) -> None:
        self.assertEqual(plain("echo `date"), "echo `date")


class TogetherTests(unittest.TestCase):
    def test_names_are_joined_once_each_the_last_by_and(self) -> None:
        self.assertEqual(together(["C"]), "C")
        self.assertEqual(together(["C", "C++", "C"]), "C and C++")
        self.assertEqual(together(["C", "C++", "Fortran"]), "C, C++ and Fortran")
        self.assertEqual(together([]), "")


if __name__ == "__main__":
    unittest.main()
