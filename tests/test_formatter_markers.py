"""Formatter markers as suppressions (docs/rules.md section 7, #883): a region or one statement needs no reason; an
`off` never turned back on, or a skip of the whole file, needs one, else it breaches `code-formatting`."""

from __future__ import annotations

import unittest

from project_validator.c_family.formatting import CLANG_FORMAT_OFF
from project_validator.checks.code_formatting import code_formatting
from project_validator.core import Status
from project_validator.ecosystems.python.analysis import FMT_OFF
from project_validator.ecosystems.rust.tools import RUSTFMT_SKIP
from project_validator.facts.suppressions import BLANKET, Marker, Suppression, formatter_marker
from tests.support import github_job, run_check

_PYTHON = {"pyproject.toml": "[project]\nname = 'a'\n"}
_RUST = {"Cargo.toml": "[package]\nname = 'a'\nversion = '0.1.0'\n"}


def _found(marker: Marker, text: str) -> list[tuple[int, bool, str]]:
    return [(each.line, each.justified, each.what) for each in (marker.find(text) if marker.find else ())]


class FoundTests(unittest.TestCase):
    def test_a_region_turned_back_on_is_none(self) -> None:
        for text in (
            "# fmt: off\nx = 1\n# fmt: on\n",
            "x = 1  # fmt: skip\n",
            "# fmt: off\n# fmt: on\n# fmt: off\n#fmt:on\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(_found(FMT_OFF, text), [])

    def test_the_last_off_never_turned_back_on_is_one_with_its_reason(self) -> None:
        cases = (
            ("x = 1\n# fmt: off\n", [(2, False, "`fmt: off` never turned back on")]),
            ("# fmt: off\n# fmt: on\ny = 2\n# fmt: off\n", [(4, False, "`fmt: off` never turned back on")]),
            ("# fmt: off - a generated table\n", [(1, True, "`fmt: off` never turned back on")]),
            ("# the table below is generated\n# fmt: off\n", [(2, True, "`fmt: off` never turned back on")]),
            ("# fmt: off -\n", [(1, False, "`fmt: off` never turned back on")]),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(_found(FMT_OFF, text), expected)

    def test_clang_format_in_either_comment(self) -> None:
        self.assertEqual(_found(CLANG_FORMAT_OFF, "// clang-format off\nint x;\n// clang-format on\n"), [])
        found = _found(CLANG_FORMAT_OFF, "int x;\n/* clang-format off */ // a hand-aligned table\n")
        self.assertEqual(found, [(2, True, "`clang-format off` never turned back on")])

    def test_rustfmt_skipping_the_whole_file(self) -> None:
        self.assertEqual(_found(RUSTFMT_SKIP, "#[rustfmt::skip]\nfn f() {}\n"), [])
        found = _found(RUSTFMT_SKIP, "#![rustfmt::skip]\n")
        self.assertEqual(found, [(1, False, "`#![rustfmt::skip]` skipping the whole file")])
        # After the file's doc comments and other inner attributes, still its header.
        found = _found(RUSTFMT_SKIP, "//! A crate.\n\n#![allow(dead_code)]\n//\n#![rustfmt::skip]\n")
        self.assertEqual(found, [(5, False, "`#![rustfmt::skip]` skipping the whole file")])

    def test_rustfmt_skipping_an_inline_module_needs_no_reason(self) -> None:
        """It skips only that module, as `#[rustfmt::skip] mod m { … }` does."""
        text = "mod generated {\n    #![rustfmt::skip]\n    fn f() {}\n}\nfn g() {}\n"
        self.assertEqual(_found(RUSTFMT_SKIP, text), [])
        self.assertEqual(_found(RUSTFMT_SKIP, "use x;\n#![rustfmt::skip]\n"), [])

    def test_black_reads_its_markers_on_comment_lines_alone(self) -> None:
        """black reads `fmt: off` as a comment of its own line: not trailing code, nor in a string."""
        for text in ('HELP = "use # fmt: off to stop"\n', "x = 1  # fmt: off\n"):
            with self.subTest(text=text):
                self.assertEqual(_found(FMT_OFF, text), [])
        self.assertEqual(_found(FMT_OFF, "def f():\n    # fmt: off\n"), [(2, False, "`fmt: off` never turned back on")])

    def test_clang_format_s_marker_in_a_string_still_counts(self) -> None:
        """Pinned: the line patterns read no C string literal (a rare spelling to find there)."""
        found = _found(CLANG_FORMAT_OFF, 'int x;\nconst char *s = "// clang-format off";\n')
        self.assertEqual([line for line, _, _ in found], [2])

    def test_each_is_a_blanket_naming_no_rule(self) -> None:
        found = list(FMT_OFF.find("# fmt: off  # generated\n") if FMT_OFF.find else ())
        self.assertEqual(
            found, [Suppression(justified=True, kind=BLANKET, line=1, reason="generated", what=found[0].what)]
        )


class FormatterMarkerTests(unittest.TestCase):
    """`formatter_marker` itself: CI's mutation run maps no test to the module-level markers it builds."""

    def test_switches_and_a_whole_file_skip(self) -> None:
        marker = formatter_marker(
            "fmt", frozenset({"Python"}), "Python", switches=(r"#\s*off\b", r"#\s*on\b"), whole=(r"#!skip", r"#")
        )
        self.assertEqual((marker.tool, marker.languages), ("fmt", frozenset({"Python"})))
        self.assertEqual(_found(marker, "# off\n# on\n"), [])
        # A comment above with words is a reason, so code stands between.
        self.assertEqual(_found(marker, "# on\nx = 1\n# off\n"), [(3, False, "`off` never turned back on")])
        self.assertEqual(_found(marker, "#!skip\n"), [(1, False, "`#!skip` skipping the whole file")])
        self.assertEqual(
            _found(marker, "#!skip  # generated\nx = 1\n# off\n"),
            [(1, True, "`#!skip` skipping the whole file"), (3, False, "`off` never turned back on")],
        )

    def test_an_off_never_turned_back_on_takes_its_reason_from_the_comment_above(self) -> None:
        """In `language`'s comment syntax. Outside a subtest: CI's mutation run counts no subtest failure."""
        marker = formatter_marker("fmt", frozenset({"Python"}), "Python", switches=(r"#\s*off\b", r"#\s*on\b"))
        found = _found(marker, "# the table below is generated\n# off\n")
        self.assertEqual(found, [(2, True, "`off` never turned back on")])

    def test_without_switches_only_the_whole_file_skip_counts(self) -> None:
        marker = formatter_marker("fmt", frozenset({"Rust"}), "Rust", whole=(r"#!\[skip\]", r"//|#!"))
        self.assertEqual(_found(marker, "// off\n#[skip]\n"), [])
        self.assertEqual(_found(marker, "// generated\n#![skip]\n"), [(2, True, "`#![skip]` skipping the whole file")])
        # Past the header (a line `//|#!` does not match), a skip is an inner item's.
        self.assertEqual(_found(marker, "fn f() {}\n#![skip]\n"), [])
        self.assertEqual(
            _found(marker, "#![skip]\nfn f() {}\n#![skip]\n"), [(1, False, "`#![skip]` skipping the whole file")]
        )

    def test_without_a_whole_file_skip_only_switches_count(self) -> None:
        marker = formatter_marker("fmt", frozenset({"C++"}), "C++", switches=(r"//\s*off", r"//\s*on"))
        self.assertEqual(_found(marker, "#!skip\n// off -- a table\n"), [(2, True, "`off` never turned back on")])


class CheckTests(unittest.TestCase):
    def test_one_without_a_reason_fails_code_formatting_where_its_formatter_or_ruff_runs(self) -> None:
        for step in ("black --check .", "ruff format --check ."):
            with self.subTest(step=step):
                result = run_check(
                    code_formatting, {**_PYTHON, "app.py": "x = 1\n# fmt: off\n", **github_job("ubuntu-latest", step)}
                )
                self.assertEqual(result.status, Status.FAIL)
                self.assertIn("app.py:2: `fmt: off` never turned back on gives no reason", result.details)

    def test_with_a_reason_or_turned_back_on_it_passes(self) -> None:
        steps = github_job("ubuntu-latest", "black --check .")
        for text in ("# fmt: off - generated\nx = 1\n", "# fmt: off\nx = 1\n# fmt: on\n"):
            with self.subTest(text=text):
                self.assertEqual(run_check(code_formatting, {**_PYTHON, "app.py": text, **steps}).status, Status.PASS)

    def test_rust_s_whole_file_skip(self) -> None:
        steps = github_job("ubuntu-latest", "cargo fmt --check")
        for text, status in (
            ("#![rustfmt::skip]\n", Status.FAIL),
            ("// generated by build.rs\n#![rustfmt::skip]\n", Status.PASS),
        ):
            with self.subTest(text=text):
                self.assertEqual(run_check(code_formatting, {**_RUST, "src/lib.rs": text, **steps}).status, status)


if __name__ == "__main__":
    unittest.main()
