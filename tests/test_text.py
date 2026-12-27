from __future__ import annotations

import unittest

from project_validator.text import JsonSyntaxError, braces, check_json, line_pattern, matching_names, pattern


class BracesTests(unittest.TestCase):
    def test_groups_expand_and_ranges_only_when_asked(self) -> None:
        self.assertEqual(braces("{1-2,a}"), ["1-2", "a"])
        self.assertEqual(braces("{1-2,a}", ranges=True), ["1", "2", "a"])
        self.assertEqual(braces("{a,b}{1-2}", ranges=True), ["a1", "a2", "b1", "b2"])
        self.assertEqual(braces("{x}"), ["{x}"])


class MatchingNamesTests(unittest.TestCase):
    def test_reports_each_name_once_in_pattern_order(self) -> None:
        patterns = (pattern("b", "bee"), pattern("a", "ay"), pattern("b", "buzz"))
        self.assertEqual(matching_names(["ay bee", "buzz"], patterns), ["b", "a"])

    def test_is_case_insensitive(self) -> None:
        self.assertEqual(matching_names(["CLANG"], (pattern("clang", "clang"),)), ["clang"])


class CheckJsonTests(unittest.TestCase):
    def test_only_json_whitespace_is_whitespace(self) -> None:
        # JSON allows only space, tab, newline and carriage return between tokens; `\s` also accepts \x0b, \x0c
        # and \x1c-\x1f, which json.loads rejects.
        for separator in ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f"):
            with self.subTest(separator=separator), self.assertRaises(JsonSyntaxError):
                check_json(f"[1{separator}]")
            with self.subTest(trailing=separator), self.assertRaises(JsonSyntaxError):
                check_json(f"[1]{separator}")
        for text in ("[1]\xa0", "[1]\u3000", "[1\u0661]"):
            with self.subTest(text=text), self.assertRaises(JsonSyntaxError):
                check_json(text)
        check_json("[1 \t\r\n]")
        check_json("[1] \t\r\n")


class LinePatternTests(unittest.TestCase):
    def test_anchors_match_each_line(self) -> None:
        """A settings line is found wherever it is in the file (#913)."""
        found = line_pattern("sound", r"^sound\s*=\s*true$")
        self.assertEqual(found.name, "sound")
        self.assertIsNotNone(found.regex.search("name = x\nsound = true\nother = 1\n"))
