"""The shared parsing model: one position type (`Span`) and one error type (`ParseError`) every reader raises."""

from __future__ import annotations

import unittest
from collections.abc import Callable

from emptyproof import yaml_support
from emptyproof.build_systems.cmake.syntax import CMakeSyntaxError
from emptyproof.build_systems.cmake.syntax import parse as parse_cmake
from emptyproof.build_systems.meson.syntax import MesonSyntaxError
from emptyproof.build_systems.meson.syntax import parse as parse_meson
from emptyproof.ecosystems.haskell.cabal import CabalSyntaxError
from emptyproof.ecosystems.haskell.cabal import parse as parse_cabal
from emptyproof.facts import Origin
from emptyproof.facts.settings import unreadable
from emptyproof.parsing import ParseError, Span, continued
from emptyproof.text import JsonSyntaxError, check_json


class SpanTests(unittest.TestCase):
    def test_a_span_reads_as_line_and_column(self) -> None:
        self.assertEqual(str(Span(3, 7)), "3:7")
        self.assertEqual(str(Span(3)), "3")
        self.assertEqual(str(Span(3, 7, end_line=4, end_column=1)), "3:7")


class ContinuedTests(unittest.TestCase):
    """One logical line from physical ones, as Make and Dockerfiles continue them."""

    def test_a_line_ending_in_the_escape_continues_on_the_next(self) -> None:
        lines = ["a \\", "  b \\", "  c", "d"]
        self.assertEqual(continued(lines, 0), (["a ", "  b ", "  c"], 3))
        self.assertEqual(continued(lines, 3), (["d"], 4))

    def test_the_escape_may_be_another_character(self) -> None:
        self.assertEqual(continued(["RUN a `", "  b"], 0, escape="`"), (["RUN a ", "  b"], 2))

    def test_lines_skipped_between_continuations_are_left_out(self) -> None:
        lines = ["RUN a \\", "# note", "", "  b"]
        self.assertEqual(
            continued(lines, 0, skipped=lambda line: not line.strip() or line.startswith("#")), (["RUN a ", "  b"], 4)
        )

    def test_a_continuation_on_the_last_line_ends_there(self) -> None:
        self.assertEqual(continued(["a \\"], 0), (["a "], 1))


class ParseErrorTests(unittest.TestCase):
    def test_the_position_is_a_span(self) -> None:
        error = ParseError("bad", 2, 5)
        self.assertEqual((error.message, str(error), error.span), ("bad", "bad", Span(2, 5)))
        self.assertEqual((error.line, error.column), (2, 5))

    def test_a_line_without_a_column_is_a_span_too(self) -> None:
        self.assertEqual(ParseError("bad", 2).span, Span(2))

    def test_no_position_is_no_span(self) -> None:
        error = ParseError("bad")
        self.assertEqual((error.span, error.line, error.column), (None, None, None))

    def test_every_readers_syntax_error_is_a_parse_error_with_its_position(self) -> None:
        cases: dict[type[ParseError], tuple[Callable[[], object], Span | None]] = {
            CMakeSyntaxError: (lambda: parse_cmake("project(x)\nif(a)\n"), Span(2)),
            MesonSyntaxError: (lambda: parse_meson("project('x')\nif true\n"), Span(3)),
            JsonSyntaxError: (lambda: check_json('{"a":\n ]'), Span(2, 2)),
            CabalSyntaxError: (lambda: parse_cabal("name: x\n\tbad: y\n"), Span(2)),
            yaml_support.YamlError: (lambda: yaml_support.load("a: [b\n"), Span(2, 1)),
        }
        for kind, (parse, span) in cases.items():
            with self.subTest(kind=kind.__name__), self.assertRaises(kind) as raised:
                parse()
            self.assertIsInstance(raised.exception, ParseError)
            self.assertIsInstance(raised.exception, ValueError)
            self.assertEqual(raised.exception.span, span)

    def test_messages_are_unchanged(self) -> None:
        with self.assertRaises(CMakeSyntaxError) as raised:
            parse_cmake("project(x)\nif(a)\n")
        self.assertEqual(str(raised.exception), "line 2: if() is never closed with endif()")
        with self.assertRaises(CabalSyntaxError) as cabal:
            parse_cabal("name: x\n\tbad: y\n")
        self.assertEqual(str(cabal.exception), "line 2: tab in indentation")


class OriginSpanTests(unittest.TestCase):
    def test_an_origin_has_no_span_unless_given_one(self) -> None:
        self.assertIsNone(Origin(path="a").span)
        self.assertEqual(Origin(path="a", span=Span(1, 2)).span, Span(1, 2))

    def test_an_origin_with_a_span_reads_path_line_column_then_its_place(self) -> None:
        """As compilers write it, so an editor or terminal opens the file there."""
        self.assertEqual(
            str(Origin(path="a", at=("jobs", "x", "steps", 3), span=Span(1, 2))), "a:1:2 (jobs.x.steps[3])"
        )
        self.assertEqual(str(Origin(path="a", span=Span(4))), "a:4")
        self.assertEqual(str(Origin(path="a", at=("x",))), "a:x")

    def test_an_unreadable_file_is_unknown_where_its_error_is(self) -> None:
        self.assertEqual(unreadable("T", "f", ParseError("bad", 4, 2)).origin, Origin(path="f", span=Span(4, 2)))
        self.assertEqual(unreadable("T", "f", ValueError("bad")).origin, Origin(path="f"))
