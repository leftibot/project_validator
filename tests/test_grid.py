from __future__ import annotations

import unittest

from project_validator.addresses import CHECKS_PAGE, checks_url
from project_validator.core import Check, Placed, Result, Status
from project_validator.grid import MARKS, render_grid
from project_validator.runner import Report
from project_validator.score import Score, score

FOOTER = f"What each check looks for, why it matters and how to fix it: [the Checks page]({CHECKS_PAGE}).\n"


def linked(name: str) -> str:
    """A check's name as the Markdown shows it: linked to the Checks page, its hyphens never broken at."""
    return f"[`{name.replace('-', chr(0x2011))}`]({checks_url(name)})"


def means(name: str) -> str:
    return f"- [What `{name}` means, and how to fix it]({checks_url(name)})\n"


def language_check(name: str, *languages: str) -> Check:
    return Check(
        name=name,
        description=name,
        run=lambda context: Result.passed(""),
        languages_from=lambda: frozenset(languages),
    )


def universal(name: str) -> Check:
    return Check(name=name, description=name, run=lambda context: Result.passed(""))


def cxx(name: str) -> Check:
    return language_check(name, "C", "C++")


def placed_report(check: Check, *places: Placed) -> Report:
    return Report(check=check, result=Result(status=Status.PASS, message="ok", places=places))


def coverage_and_formatting() -> list[Report]:
    coverage = Report(
        check=cxx("coverage"),
        result=Result(
            status=Status.FAIL,
            message="C++: fine; Python: none",
            places=(
                Placed(ecosystem="C++", unit=".", result=Result.passed("fine"), tools=("gcovr",)),
                Placed(ecosystem="Python", unit="tools", result=Result.failed("none")),
            ),
        ),
    )
    formatting = Report(
        check=cxx("code-formatting"),
        result=Result(
            status=Status.PASS,
            message="ok",
            places=(Placed(ecosystem="C++", unit=".", result=Result.passed("ok"), tools=("clang-format",)),),
        ),
    )
    return [coverage, formatting]


class RenderGridTests(unittest.TestCase):
    def test_a_grid_of_two_ecosystems_in_two_units(self) -> None:
        self.assertEqual(
            render_grid(coverage_and_formatting()),
            "# project_validator results\n\n✅ pass · ⚠️ warn · ❌ fail · ❔ unknown · ⏭️ skip · — does not apply\n\n"
            "## Results by ecosystem\n\n"
            "| Check | C++ in the root | Python in tools |\n|---|---|---|\n"
            f"| {linked('coverage')} | ✅ gcovr | ❌ |\n"
            f"| {linked('code-formatting')} | ✅ clang-format | — |\n\n"
            "## Findings\n\n"
            '<details><summary>❌ <a id="check-coverage"></a><code>coverage</code></summary>\n\n'
            '- ❌ <a id="check-coverage--python--tools"></a>Python in tools: none\n'
            '- ✅ <a id="check-coverage--cpp--root"></a>C++: fine\n' + means("coverage") + "\n</details>\n\n"
            "<details><summary>✅ 1 check passes</summary>\n\n"
            f"{linked('code-formatting').replace(chr(0x2011), '-')}\n\n</details>\n\n" + FOOTER,
        )

    def test_several_passing_checks_are_counted_and_named(self) -> None:
        failing = Report(check=universal("failing"), result=Result.failed("no"))
        passing = [placed_report(universal(name)) for name in ("first", "second")]
        names = f"{linked('first')}, {linked('second')}"
        self.assertIn(
            f"<details><summary>✅ 2 checks pass</summary>\n\n{names}\n\n</details>\n",
            render_grid([failing, *passing]),
        )

    def test_one_unit_heads_columns_by_ecosystem_alone(self) -> None:
        reports = [
            Report(
                check=cxx("a"),
                result=Result(
                    status=Status.PASS,
                    message="ok",
                    places=(
                        Placed(ecosystem="Python", unit=".", result=Result.passed("ok")),
                        Placed(ecosystem="C++", unit=".", result=Result.passed("ok")),
                    ),
                ),
            )
        ]
        self.assertIn(f"| Check | C++ | Python |\n|---|---|---|\n| {linked('a')} | ✅ | ✅ |\n", render_grid(reports))

    def test_no_ecosystem_recognised_is_said(self) -> None:
        # A project of no recognised ecosystem: the language checks skip without a place, so the grid has no column.
        skipped = Report(
            check=cxx("coverage"), result=Result.skipped("not applicable to a project of no recognised language")
        )
        page = render_grid([skipped, Report(check=universal("license"), result=Result.passed("MIT"))])
        self.assertIn("## Results by ecosystem\n\nNo ecosystem was recognised in this project", page)
        self.assertIn("## Whole project\n", page)
        self.assertNotIn("No ecosystem", render_grid([Report(check=universal("license"), result=Result.passed("MIT"))]))

    def test_whole_project_table_and_skipped_marks(self) -> None:
        ci = Report(check=universal("ci-present"), result=Result.passed("found"))
        skipped = Report(
            check=cxx("hardening"),
            result=Result(
                status=Status.SKIP,
                message="n/a",
                places=(Placed(ecosystem="C++", unit=".", result=Result.skipped("n/a")),),
            ),
        )
        self.assertEqual(
            render_grid([ci, skipped]),
            "# project_validator results\n\n✅ pass · ⚠️ warn · ❌ fail · ❔ unknown · ⏭️ skip · — does not apply\n\n"
            f"## Results by ecosystem\n\n| Check | C++ |\n|---|---|\n| {linked('hardening')} | ⏭️ |\n\n"
            f"## Whole project\n\n| Check | Result |\n|---|---|\n| {linked('ci-present')} | ✅ found |\n\n" + FOOTER,
        )

    def test_a_language_scoped_result_without_places_fills_the_columns_it_applies_to(self) -> None:
        bare = Report(check=language_check("x", "C", "C++"), result=Result.passed("fine"))
        out = render_grid([*coverage_and_formatting(), bare])
        self.assertIn(f"| {linked('x')} | ✅ | — |\n", out)

    def test_details_and_pipes(self) -> None:
        warned = Report(check=universal("x"), result=Result.warned("a | b", "d1", cause="core-only"))
        out = render_grid([warned])
        self.assertIn(f"| {linked('x')} | ⚠️ a \\| b |", out)
        self.assertTrue(
            out.endswith(
                '## Findings\n\n<details><summary>⚠️ <a id="check-x"></a><code>x</code>: a | b</summary>\n\n- d1\n'
                + means("x")
                + "\n</details>\n\n"
                + FOOTER
            ),
            out,
        )

    def test_tools_are_escaped_and_marks_cover_every_status(self) -> None:
        piped = Report(
            check=cxx("p"),
            result=Result(
                status=Status.PASS,
                message="ok",
                places=(Placed(ecosystem="C++", unit=".", result=Result.passed("ok"), tools=("a|b",)),),
            ),
        )
        self.assertIn(f"| {linked('p')} | ✅ a\\|b |", render_grid([piped]))
        self.assertEqual(set(MARKS), set(Status))

    def test_markdown_in_messages_details_and_tools_is_escaped(self) -> None:
        report = Report(
            check=cxx("p"),
            result=Result(
                status=Status.WARN,
                message="git rm -r --cached <path>",
                details=("consider ignoring __pycache__/",),
                places=(
                    Placed(ecosystem="C++", unit=".", result=Result.warned("w", cause="core-only"), tools=("![a](b)",)),
                ),
                causes=("core-only",),
            ),
        )
        out = render_grid([report])
        self.assertIn(f"| {linked('p')} | ⚠️ !\\[a\\](b) |", out)
        self.assertIn(
            '<summary>⚠️ <a id="check-p"></a><a id="check-p--cpp--root"></a><code>p</code>: '
            "git rm -r --cached &lt;path&gt;</summary>\n",
            out,
        )
        self.assertIn("\n- consider ignoring \\_\\_pycache\\_\\_/\n", out)

    def test_an_ecosystem_wide_result_spans_the_units_of_its_ecosystem(self) -> None:
        matrix = Report(
            check=language_check("platform-matrix", "C", "C++", "Python"),
            result=Result(
                status=Status.PASS,
                message="ok",
                places=(Placed(ecosystem="Python", unit="", result=Result.passed("ok")),),
            ),
        )
        formatting = placed_report(
            cxx("code-formatting"),
            Placed(ecosystem="C++", unit=".", result=Result.passed("ok")),
            Placed(ecosystem="Python", unit="py", result=Result.passed("ok")),
        )
        out = render_grid([matrix, formatting])
        self.assertIn(
            f"| Check | C++ in the root | Python in py |\n|---|---|---|\n| {linked('platform-matrix')} | — | ✅ |\n",
            out,
        )
        self.assertNotIn("Python in the root", out)

    def test_an_ecosystem_with_only_a_whole_project_place_is_headed_by_its_label(self) -> None:
        matrix = Report(
            check=cxx("platform-matrix"),
            result=Result(
                status=Status.FAIL,
                message="no",
                places=(
                    Placed(ecosystem="C++", unit=".", result=Result.passed("ok")),
                    Placed(ecosystem="Rust", unit="", result=Result.failed("no")),
                ),
            ),
        )
        self.assertIn(
            f"| Check | Rust | C++ in the root |\n|---|---|---|\n| {linked('platform-matrix')} | ❌ | ✅ |\n",
            render_grid([matrix]),
        )

    def test_a_legend_leads(self) -> None:
        self.assertTrue(
            render_grid([Report(check=universal("x"), result=Result.passed("ok"))]).startswith(
                "# project_validator results\n\n✅ pass · ⚠️ warn · ❌ fail · ❔ unknown · ⏭️ skip · — does not apply\n\n"
            )
        )

    def test_nothing_to_show(self) -> None:
        self.assertEqual(render_grid([]), "")


def _wide(units: tuple[str, ...], ecosystems: int) -> str:
    """The grid of one check passing in each of `units` for `ecosystems` ecosystems each."""
    places = tuple(
        Placed(ecosystem=f"E{index}", unit=unit, result=Result.passed("ok"))
        for unit in units
        for index in range(ecosystems)
    )
    return render_grid([placed_report(cxx("a"), *places)])


class WideGridTests(unittest.TestCase):
    """Past `MOST_COLUMNS` (8) columns, a grid of several units is a table per unit (#714)."""

    def test_nine_columns_over_three_units_are_a_table_per_unit(self) -> None:
        out = _wide((".", "lib", "tools"), 3)
        self.assertIn(
            "## Results by ecosystem\n\n### In the root\n\n| Check | E0 | E1 | E2 |\n|---|---|---|---|\n"
            f"| {linked('a')} | ✅ | ✅ | ✅ |\n\n### In lib\n\n",
            out,
        )
        self.assertIn("\n### In tools\n\n| Check | E0 | E1 | E2 |\n", out)

    def test_eight_columns_over_two_units_are_one_table(self) -> None:
        root = " | ".join(f"E{index} in the root" for index in range(4))
        lib = " | ".join(f"E{index} in lib" for index in range(4))
        self.assertIn(f"| Check | {root} | {lib} |\n", _wide((".", "lib"), 4))

    def test_nine_columns_in_one_unit_are_one_table(self) -> None:
        out = _wide((".",), 9)
        self.assertIn("| Check | E0 | E1 | E2 | E3 | E4 | E5 | E6 | E7 | E8 |\n", out)
        self.assertNotIn("### In", out)


class GridColumnsTests(unittest.TestCase):
    def test_the_root_comes_first_whatever_the_other_units_are_called(self) -> None:
        """A MATLAB package folder (`+shop`) sorts before `.` by name: the root still leads."""
        places = (
            Placed(ecosystem="C", unit="+shop", result=Result.passed("ok")),
            Placed(ecosystem="C", unit=".", result=Result.passed("ok")),
        )
        self.assertIn("| Check | C in the root | C in +shop |\n", render_grid([placed_report(cxx("a"), *places)]))

    def test_a_cell_names_each_tool_that_ran(self) -> None:
        place = Placed(ecosystem="C", unit=".", result=Result.passed("ok"), tools=("clang-tidy", "cppcheck"))
        self.assertIn("| ✅ clang-tidy, cppcheck |\n", render_grid([placed_report(cxx("a"), place)]))


class MarkdownScoreTests(unittest.TestCase):
    """The score and its tables lead the Markdown report, each after a blank line so GitHub renders it (#549)."""

    def scored(self) -> Score:
        from tests.test_score import FAIL, WARN, place, report

        return score([report("static-analysis", FAIL, place(FAIL)), report("tests-run", WARN, place(WARN))])

    def test_the_score_comes_before_the_grid_and_the_findings(self) -> None:
        out = render_grid(coverage_and_formatting(), scored=self.scored())
        self.assertLess(out.index("## Score\n\n**"), out.index("## Results by ecosystem"))
        self.assertLess(out.index("### Next steps"), out.index("## Results by ecosystem"))
        self.assertLess(out.index("## Results by ecosystem"), out.index("## Findings"))

    def test_the_next_steps_are_a_table(self) -> None:
        out = render_grid([], scored=self.scored())
        self.assertIn("### Next steps\n\n| Points | Gate | Where | What to do |\n|---|---|---|---|\n| +", out)
        self.assertIn(
            f'| <a id="step-static-analysis--cpp--root"></a>[`static-analysis`]({checks_url("static-analysis")}) '
            "| C++ |",
            out,
        )

    def test_each_kind_of_next_step_says_its_gate_where_and_what_to_do(self) -> None:
        from tests.test_score import each_kind_of_step

        found = each_kind_of_step()
        self.assertIn(
            "\n\n### Next steps\n\n| Points | Gate | Where | What to do |\n|---|---|---|---|\n"
            f'| +33.3 | <a id="{found.next_steps[0].id}"></a>not read | ci.yml:7 '
            "| the action o/a@v1: its action.yml is not read; pass --fetch to read it |\n"
            f'| +33.3 | <a id="step-coverage--cpp--lib"></a>[`coverage`]({checks_url("coverage")}) '
            "| C++ in lib | run gcovr |\n"
            f'| +25.0 | <a id="step-fuzz-testing--cpp--root"></a>[`fuzz-testing`]({checks_url("fuzz-testing")}) '
            "| C++ |  |\n"
            f'| +8.3 | <a id="step-license--project"></a>[`license`]({checks_url("license")}) '
            "| the whole project | license FAIL |\n",
            render_grid([], scored=found),
        )

    def test_where_points_are_lost_is_a_table_with_its_pipes_escaped(self) -> None:
        from tests.test_score import FAIL, place, report

        out = render_grid([], scored=score([report("static-analysis", FAIL, place(FAIL, unit="a|b"))]))
        self.assertIn(
            "### Where points are lost\n\n| Points | Cause | What corrects it | Slots |\n|---|---|---|---|\n", out
        )
        self.assertIn("C++ in a\\|b", out)
        self.assertIn("| -", out)

    def test_the_breakdown_is_a_table(self) -> None:
        out = render_grid([], scored=self.scored())
        self.assertIn("### By language\n\n| Language | Gates in place | Slots filled |\n|---|---|---|\n| C++ |", out)

    def test_the_slots_filled_are_rounded(self) -> None:
        from tests.test_score import PASS, WARN, place, report

        sizes = {("C++", "."): 1 / 3, ("Python", "."): 2 / 3}
        reports = [
            report("static-analysis", WARN, place(WARN)),
            report("tests-run", PASS, place(PASS, ecosystem="Python")),
        ]
        self.assertIn("| C++ | 50% | 0.33 of 0.67 |", render_grid([], scored=score(reports, sizes=sizes)))

    def test_a_cause_names_its_heaviest_slots_and_counts_the_rest(self) -> None:
        from tests.test_score import FAIL, place, report

        failing = [report(f"gate-{n}", FAIL, place(FAIL)) for n in range(5)]
        out = render_grid([], scored=score(failing))
        self.assertIn("<br>and 2 more |", out)

    def test_a_full_score_says_every_gate_is_in_place(self) -> None:
        from tests.test_score import PASS, place, report

        out = render_grid([], scored=score([report("tests-run", PASS, place(PASS))]))
        self.assertIn("## Score\n\n**100%** · 1 gate in place\n", out)
        self.assertNotIn("### Next steps", out)
        self.assertNotIn("### Where points are lost", out)

    def test_an_unknown_answer_is_marked_as_unknown_not_as_a_second_failure(self) -> None:
        self.assertEqual(MARKS[Status.UNKNOWN], "❔")


class AuxiliaryGridTests(unittest.TestCase):
    """Auxiliary code is named in its column's heading and once per place in the findings, not per cell (#549)."""

    REPORT = Report(
        check=cxx("coverage"),
        result=Result(
            status=Status.FAIL,
            message="C++: none; Python (tests only): none",
            details=("C++: run gcovr", "Python (tests only): run coverage.py", "Python (tests only): a warning"),
            places=(
                Placed(ecosystem="C++", unit=".", result=Result.failed("none", "run gcovr")),
                Placed(
                    ecosystem="Python",
                    unit=".",
                    result=Result.warned("none", "run coverage.py", "a warning", cause="core-only"),
                    auxiliary=("only in test code",),
                ),
            ),
        ),
    )

    def test_the_column_heading_names_it_and_the_cells_do_not(self) -> None:
        out = render_grid([self.REPORT])
        self.assertIn(f"| Check | C++ | Python (tests only) |\n|---|---|---|\n| {linked('coverage')} | ❌ | ⚠️ |\n", out)

    def test_code_apart_in_a_unit_has_a_column_beside_its_product(self) -> None:
        """Tests beside the product, in its unit, are judged in a place of their own (#714): a column of their own."""
        apart = Placed(ecosystem="Python", unit=".", result=Result.failed("none"), auxiliary=("only in test code",))
        reports = [
            placed_report(
                cxx("static-analysis"), Placed(ecosystem="Python", unit=".", result=Result.passed("ok")), apart
            ),
            placed_report(cxx("coverage"), Placed(ecosystem="Python", unit=".", result=Result.passed("ok"))),
        ]
        out = render_grid(reports)
        self.assertIn(
            f"| Check | Python | Python (tests only) |\n|---|---|---|\n| {linked('static-analysis')} | ✅ | ❌ |\n"
            f"| {linked('coverage')} | ✅ | — |\n",
            out,
        )

    def test_the_findings_name_each_place_once_with_its_details_below(self) -> None:
        out = render_grid([self.REPORT])
        self.assertTrue(
            out.endswith(
                '<details><summary>❌ <a id="check-coverage"></a><code>coverage</code></summary>\n\n'
                '- ❌ <a id="check-coverage--cpp--root"></a>C++: none\n  - run gcovr\n'
                '- ⚠️ <a id="check-coverage--python--root--auxiliary"></a>Python (tests only): none\n'
                "  - run coverage.py\n  - a warning\n" + means("coverage") + "\n</details>\n\n" + FOOTER
            ),
            out,
        )
