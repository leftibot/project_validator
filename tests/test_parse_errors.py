"""Where a reader says a file breaks, and its message: users see these, so they are asserted exactly."""

from __future__ import annotations

import unittest

from emptyproof.build_systems.meson.syntax import MesonSyntaxError
from emptyproof.build_systems.meson.syntax import parse as parse_meson
from emptyproof.ecosystems.docker.dockerfile import parse as parse_dockerfile
from emptyproof.ecosystems.haskell.cabal import CabalSyntaxError
from emptyproof.ecosystems.haskell.cabal import parse as parse_cabal
from emptyproof.facts.wellformed import ParseError
from emptyproof.text import JsonSyntaxError, check_json


def _json_error(text: str) -> tuple[str, int | None, int | None]:
    try:
        check_json(text)
    except JsonSyntaxError as error:
        return str(error), error.line, error.column
    raise AssertionError(f"{text!r} parsed")


def _dockerfile_error(text: str) -> tuple[str, int | None, int | None]:
    try:
        parse_dockerfile("Dockerfile", text.encode())
    except ParseError as error:
        return error.message, error.line, error.column
    raise AssertionError(f"{text!r} parsed")


class JsonPositionTests(unittest.TestCase):
    def test_the_line_and_column_of_the_token_that_breaks_it(self) -> None:
        cases = (("[1,\n  ]", 2, 3), ('{\n  "a" 1\n}', 2, 7), ("[1,\n2,\n\n   ,3]", 4, 4), ("\n}", 2, 1))
        for text, line, column in cases:
            with self.subTest(text=text):
                self.assertEqual(_json_error(text), ("malformed JSON", line, column))

    def test_an_unfinished_value_breaks_at_its_end(self) -> None:
        self.assertEqual(_json_error("  [1, 2"), ("malformed JSON", 1, 8))

    def test_content_after_the_value_breaks_where_it_starts(self) -> None:
        self.assertEqual(_json_error("[1]\n x"), ("malformed JSON", 2, 2))
        self.assertEqual(_json_error('{"a": 1}  ,'), ("malformed JSON", 1, 11))

    def test_a_value_left_open_at_the_top_level_is_malformed(self) -> None:
        # A comma or colon after a value continues it, so the text is not one value.
        for text, column in ((",", 1), ('"a":', 4), ("1,", 2), ('"a" :', 5)):
            with self.subTest(text=text):
                self.assertEqual(_json_error(text), ("malformed JSON", 1, column))


class DockerfilePositionTests(unittest.TestCase):
    def test_each_problem_is_reported_at_its_instruction(self) -> None:
        cases = {
            "FROM alpine\nBOGUS x\n": ("unknown instruction BOGUS", 2, 1),
            "FROM alpine\n\nRUN\n": ("RUN has no arguments", 3, 1),
            "ARG A=1\nARG B=2\n": ("no build stage: a Dockerfile needs a FROM", 2, 1),
            "ARG A=1\nRUN x\nFROM a\n": ("the first instruction is RUN, not FROM", 2, 1),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_dockerfile_error(text), expected)

    def test_an_empty_dockerfile_has_no_position(self) -> None:
        self.assertEqual(
            _dockerfile_error("# only a comment\n"), ("no instructions: a Dockerfile starts with FROM", None, None)
        )


class OtherReaderErrorTests(unittest.TestCase):
    def test_meson_nested_too_deeply_names_the_line(self) -> None:
        with self.assertRaises(MesonSyntaxError) as raised:
            parse_meson("x = 1\ny = " + "(" * 100_000 + "1" + ")" * 100_000 + "\n")
        self.assertEqual(str(raised.exception), "line 2: nested too deeply to read")

    def test_cabal_tab_indentation_names_the_line(self) -> None:
        with self.assertRaises(CabalSyntaxError) as raised:
            parse_cabal("name: x\n\nlibrary\n\tbuild-depends: base\n")
        self.assertEqual(str(raised.exception), "line 4: tab in indentation")


if __name__ == "__main__":
    unittest.main()
