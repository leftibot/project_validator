"""The command line's surface: defaults, flags, choices, help text and JSON listing shapes.

The behaviour behind each option is tested where it is used."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from emptyproof.api import options_of
from emptyproof.cli import _analyse_options, _parser, main
from emptyproof.core import DEFAULT_MAX_FILE_SIZE, Options
from emptyproof.views import console
from tests.support import FIXTURES, earlier_score, json_output


def _normalised(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _run(*arguments: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(list(arguments))
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, out.getvalue(), err.getvalue()


# Each option and its documented default.
DEFAULTS = {
    "path": Path("."),
    "only": [],
    "skip": [],
    "format": "text",
    "color": "auto",
    "exclude": [],
    "auxiliary": [],
    "strict": False,
    "plugin_dir": [],
    "max_file_size": DEFAULT_MAX_FILE_SIZE,
    "allow_official_tags": False,
    "allow_unknown": False,
    "score": False,
    "require": [],
    "min_completeness": None,
    "html": None,
    "verbose": False,
    "tui": False,
    "explain": None,
    "list": False,
    "support_matrix": False,
}


class ParserDefaultsTests(unittest.TestCase):
    def test_every_option_has_its_documented_default(self) -> None:
        arguments = _parser().parse_args([])
        for name, value in DEFAULTS.items():
            with self.subTest(option=name):
                self.assertEqual(getattr(arguments, name), value)

    def test_the_defaults_make_the_default_options(self) -> None:
        self.assertEqual(options_of(_analyse_options(_parser().parse_args([]))), Options())

    def test_each_check_option_reaches_the_options(self) -> None:
        arguments = _parser().parse_args(
            [
                *("--max-file-size", "2"),
                *("--allow-official-tags", "--allow-unknown", "--fetch"),
                *("--local-checks", "check.sh"),
            ]
        )
        self.assertEqual(
            options_of(_analyse_options(arguments)),
            Options(
                max_file_size=2 * 1024 * 1024,
                allow_official_tags=True,
                allow_unknown=True,
                local_checks="check.sh",
                fetch=True,
            ),
        )

    def test_a_usage_error_is_written_to_stderr(self) -> None:
        code, output, errors = _run("--only", "nothing", ".")
        self.assertEqual((code, output), (2, ""))
        self.assertTrue(errors.startswith("usage: emptyproof"), errors)
        self.assertIn("unknown check: nothing", errors)

    def test_a_redirected_report_is_written_as_utf_8(self) -> None:
        piped = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with contextlib.redirect_stdout(piped):
            main(["--list"])
        self.assertEqual(piped.encoding, "utf-8")
        terminal = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(terminal, "isatty", return_value=True), contextlib.redirect_stdout(terminal):
            main(["--list"])
        self.assertEqual(terminal.encoding, "cp1252")

    def test_repeatable_options_accumulate(self) -> None:
        arguments = _parser().parse_args(
            ["--only", "license", "--only", "tests-run", "--exclude", "a", "--exclude", "b/c", "--auxiliary", "docs"]
        )
        self.assertEqual(arguments.only, ["license", "tests-run"])
        self.assertEqual([str(path) for path in arguments.exclude], ["a", "b/c"])
        self.assertEqual(arguments.auxiliary, ["docs"])
        self.assertEqual(_parser().parse_args(["--primary", "c++", "--primary", "src/"]).primary, ["c++", "src/"])


class ParserChoicesTests(unittest.TestCase):
    def test_an_unknown_format_or_color_is_a_usage_error(self) -> None:
        for arguments in (("--format", "xml"), ("--color", "sometimes"), ("--require-tier", "auxiliary")):
            with self.subTest(arguments=arguments):
                code, _, errors = _run(*arguments)
                self.assertEqual(code, 2)
                self.assertIn("invalid choice", errors)

    def test_the_documented_choices_are_accepted(self) -> None:
        parser = _parser()
        for choice in ("text", "json", "markdown"):
            self.assertEqual(parser.parse_args(["--format", choice]).format, choice)
        for choice in ("auto", "always", "never"):
            self.assertEqual(parser.parse_args(["--color", choice]).color, choice)
        self.assertEqual(parser.parse_args(["--require-tier", "core"]).require_tier, "core")
        self.assertIsNone(parser.parse_args([]).require_tier)


class HelpTests(unittest.TestCase):
    def test_the_description_and_main_options_say_exactly_what_they_do(self) -> None:
        parser = _parser()
        self.assertEqual(
            parser.description,
            "Score how well a project's engineering practices are enforced, from its build, CI and tool configuration.",
        )
        text = f" {_normalised(parser.format_help())} "
        for line in (
            "path project to validate (default: .)",
            "--only CHECKS run only these checks",
            "--skip CHECKS do not run these checks",
            "--strict treat warnings as failures",
            "--plugin-dir DIR load extra plugins from DIR/*.py",
        ):
            with self.subTest(line=line):
                self.assertIn(f" {line} ", text)

    def test_plugin_directories_accumulate_as_paths(self) -> None:
        arguments = _parser().parse_args(["--plugin-dir", "a", "--plugin-dir", "b"])
        self.assertEqual(arguments.plugin_dir, [Path("a"), Path("b")])

    def test_the_help_names_the_program_and_describes_it(self) -> None:
        code, output, _ = _run("--help")
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith("usage: emptyproof"))
        self.assertIn(
            "Score how well a project's engineering practices are enforced, from its build, CI and tool configuration.",
            _normalised(output),
        )

    def test_the_help_describes_every_option(self) -> None:
        parser = _parser()
        text = _normalised(parser.format_help())
        for action in parser._actions:
            if action.help in (None, argparse.SUPPRESS):
                continue
            with self.subTest(option=action.dest):
                self.assertIn(_normalised(str(action.help) % {"default": action.default}), text)
                if action.metavar:
                    self.assertIn(str(action.metavar), text)

    def test_the_help_says_how_to_choose_the_code_judged(self) -> None:
        text = _normalised(_parser().format_help())
        for promise in (
            "--exclude DIR leave DIR, relative to the project, out of the validation, for trying things; the project "
            "names its test data in .emptyproof.toml",
            "--auxiliary WHAT judge this code as auxiliary, not the product's: by role (tooling, docs, example, "
            "benchmark, test), language or ecosystem (python, c++), or directory (scripts/); labelled, it weighs half; "
            "may be repeated; for trying things: the project names its auxiliary code in .emptyproof.toml",
            "--primary WHAT judge only this code as the product's, every other language's as auxiliary: by language "
            "or ecosystem (python, c++) or directory (src/); formats are judged as they are; may be repeated; not with "
            "--auxiliary",
        ):
            with self.subTest(promise=promise):
                self.assertIn(_normalised(promise), text)

    def test_the_help_says_which_score_options_change_the_exit_code(self) -> None:
        text = _normalised(_parser().format_help())
        for promise in (
            "also score the project's tooling: the share of the quality gates that apply to it that are in place "
            "(100%: all of them; extra credit above for complementary tools), and the next steps (the statuses and "
            "exit code do not change)",
            "--require CHECKS exit 3 unless every slot of these checks is in place (a check that applies nowhere is "
            "met)",
            "--require-tier {core} core: decide the exit by product code alone, leaving out auxiliary code (tests, the "
            "documentation site, what --auxiliary names); the report and score still show it",
            "test), language or ecosystem (python, c++), or directory (scripts/); labelled, it weighs half; may be",
            "--min-completeness PERCENT exit 3 unless the score, the weighted share of the gates in place without "
            "extra credit, is at least this (0 to 100)",
        ):
            with self.subTest(promise=promise):
                self.assertIn(_normalised(promise), text)


class ListingFormatTests(unittest.TestCase):
    def test_list_as_json_is_indented_by_two(self) -> None:
        code, output, _ = _run("--list", "--format", "json")
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith('{\n  "format": "checks"'), output[:40])
        self.assertIsInstance(json_output(output, "checks"), list)

    def test_the_support_matrix_as_json_is_indented_by_two_and_ends_with_one_newline(self) -> None:
        code, output, _ = _run("--support-matrix", "--format", "json")
        self.assertEqual(code, 0)
        self.assertTrue(output.startswith('{\n  "'), output[:40])
        self.assertTrue(output.endswith("}\n") and not output.endswith("\n\n"))
        self.assertIsInstance(json_output(output, "support-matrix"), dict)

    def test_the_support_matrix_as_markdown_ends_with_one_newline(self) -> None:
        _, output, _ = _run("--support-matrix")
        self.assertTrue(output.endswith("\n") and not output.endswith("\n\n"))

    def test_list_as_text_and_markdown_differ(self) -> None:
        _, text, _ = _run("--list")
        _, markdown, _ = _run("--list", "--format", "markdown")
        self.assertTrue(markdown.lstrip().startswith("|"), markdown[:40])
        self.assertFalse(text.lstrip().startswith("|"), text[:40])


class PrintAnalysisTests(unittest.TestCase):
    """How each format is printed, through the command line."""

    def _printed(self, *arguments: str) -> tuple[str, str]:
        _, output, errors = _run(*arguments, "--only", "license", str(FIXTURES / "bare_python"))
        return output, errors

    def test_json_is_indented_by_two(self) -> None:
        printed, _ = self._printed("--format", "json")
        self.assertEqual(printed, json.dumps(json.loads(printed), indent=2) + "\n")

    def test_html_and_markdown_end_as_their_page_does(self) -> None:
        page, _ = self._printed("--format", "html")
        self.assertTrue(page.endswith("</html>\n") and not page.endswith("\n\n"), page[-20:])
        markdown, _ = self._printed("--format", "markdown")
        self.assertTrue(markdown.endswith("\n") and not markdown.endswith("\n\n"), markdown[-20:])

    def test_html_prints_no_comparison_after_the_page(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            before = earlier_score(folder, "--only", "license", str(FIXTURES / "bare_python"))
            page, _ = self._printed("--format", "html", "--compare", str(before))
        self.assertTrue(page.endswith("</html>\n"), page[-40:])

    def test_the_html_file_is_written_as_utf_8(self) -> None:
        with mock.patch.object(Path, "write_text", autospec=True) as written:
            self._printed("--html", "report.html")
        [(path, page), keywords] = written.call_args
        self.assertEqual((path, keywords), (Path("report.html"), {"encoding": "utf-8"}))
        self.assertTrue(page.startswith("<!DOCTYPE html>"))

    def test_colour_prints_through_the_console_view(self) -> None:
        out = io.StringIO()
        with (
            mock.patch.object(console, "available", return_value=True),
            mock.patch.object(console, "render") as rendered,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            main(["--color", "always", "-v", "--only", "license", str(FIXTURES / "bare_python")])
        [(_, stream), keywords] = rendered.call_args
        self.assertEqual((stream, keywords), (out, {"verbose": True}))

    def test_colour_without_rich_says_how_to_install_it(self) -> None:
        with mock.patch.object(console, "available", return_value=False):
            _, errors = self._printed("--color", "always")
        self.assertIn("note: install rich for colored output (pip install emptyproof[pretty])", errors.splitlines())

    def test_the_comparison_follows_the_report_one_change_a_line(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("emptyproof.comparison.Comparison.lines", return_value=["one", "two"]) as lines,
        ):
            before = earlier_score(folder, "--only", "license", str(FIXTURES / "bare_python"))
            printed, _ = self._printed("--compare", str(before), "--color", "never")
        self.assertTrue(printed.endswith("\n\none\ntwo\n"), printed[-40:])
        lines.assert_called_once_with(str(before), markdown=False)
        lines.reset_mock()
        with tempfile.TemporaryDirectory() as folder:
            before = earlier_score(folder, "--only", "license", str(FIXTURES / "bare_python"))
            with mock.patch("emptyproof.comparison.Comparison.lines", return_value=["one"]) as lines:
                self._printed("--compare", str(before), "--format", "markdown")
        lines.assert_called_once_with(str(before), markdown=True)


if __name__ == "__main__":
    unittest.main()
