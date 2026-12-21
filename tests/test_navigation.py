"""Navigation between the views and to the docs (upstream #551): every link in a report finds its target.

Checks link the Checks page, languages their ecosystem's page, details the file they name."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import re
import tempfile
import unittest
from typing import ClassVar
from unittest import mock

from project_reports import site
from project_validator import grid
from project_validator.addresses import SITE, check_id, checks_url, loss_id
from project_validator.analysis import Analysis, Git, analyse
from project_validator.core import Detail, Placed, Result
from project_validator.plugins import discover
from project_validator.runner import Report
from project_validator.score import NextStep, Score
from project_validator.views import html, tui
from tests import build_site
from tests.support import make_context, temp_project
from tests.test_grid import cxx, language_check, linked, placed_report, universal
from tests.test_score import FAIL, WARN, each_kind_of_step, place, report, scored

PROJECT = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "",
    "scripts/release.py": "",
    ".github/workflows/ci.yml": "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n      - run: cmake -B build && cmake --build build\n",
}
GIT = Git(commit="c" * 40, branch="main", web="https://github.com/o/r")


def analysed(files: dict[str, str] = PROJECT) -> Analysis:
    with temp_project(files) as root:
        return analyse(make_context(root), discover().checks)


def _check_links(analysis: Analysis, check: str) -> str:
    """The links under `check`'s result in `analysis`'s report."""
    document = html.render(analysis)
    found = document[document.index(f'id="{check_id(check)}"') :]
    start = found.index('<p class="check-links">')
    return found[start : found.index("</p>", start) + len("</p>")]


class HtmlLinkTests(unittest.TestCase):
    analysis: ClassVar[Analysis]
    document: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.analysis = analysed()
        cls.document = html.render(cls.analysis)

    def _ids(self) -> set[str]:
        return set(re.findall(r' id="([^"]+)"', self.document))

    def test_every_link_inside_the_report_finds_its_target(self) -> None:
        targets = set(re.findall(r'href="#([^"]+)"', self.document))
        self.assertEqual(targets - self._ids(), set())

    def test_each_check_says_what_it_means_where_its_steps_are_and_what_it_loses(self) -> None:
        scored = self.analysis.score
        if scored is None:
            self.fail("the analysis has no score")
        step = scored.next_steps[0]
        check = self.document[self.document.index(f'id="check-{step.check}"') :]
        links = check[check.index('<p class="check-links">') : check.index("</details>")]
        worth = sum(found.points for found in scored.next_steps if found.check == step.check)
        self.assertIn(f"Worth +{worth:.1f}", links)
        self.assertIn(f'<a href="#{step.id}">in Next steps ↑</a>', links)
        cause = next(each.cause for each in scored.losses() if any(lost.check == step.check for lost in each.slots))
        self.assertIn(f'<a href="#{loss_id(cause)}">in Points lost ↑</a>', links)
        self.assertIn(f'<a href="{checks_url(step.check)}">what this check means ↗</a>', links)

    def test_a_check_s_links_name_its_own_first_cause(self) -> None:
        found = scored(report("tests-run", FAIL, place(FAIL)), report("coverage", WARN, place(WARN)))
        self.assertEqual(
            _check_links(dataclasses.replace(self.analysis, score=found), "coverage"),
            '<p class="check-links">Worth +25.0 · <a href="#step-coverage--cpp--root">in Next steps ↑</a> · '
            '<a href="#loss-core-only">in Points lost ↑</a> · '
            f'<a href="{checks_url("coverage")}">what this check means ↗</a></p>',
        )

    def test_a_check_with_nothing_to_do_only_says_what_it_means(self) -> None:
        check = self.document[self.document.index('id="check-large-files"') :]
        links = check[check.index('<p class="check-links">') : check.index("</p>", check.index("check-links"))]
        self.assertNotIn("Worth", links)
        self.assertNotIn("Points lost", links)
        self.assertIn(checks_url("large-files"), links)

    def test_the_hero_steps_and_the_lost_slots_link_their_places(self) -> None:
        hero = self.document[self.document.index("<h3>Next steps</h3>") : self.document.index("All next steps")]
        self.assertTrue(re.search(r'<a href="#check-[a-z-]+--[a-z-]+(--[a-z-]+)?"><code>', hero))
        lost = self.document[self.document.index('id="lost"') : self.document.index('id="next"')]
        self.assertTrue(re.search(r'<ul class="slots"><li><a href="#check-', lost))
        self.assertIn('id="loss-absent"', lost)

    def test_a_matrix_row_links_its_check(self) -> None:
        matrix = self.document[self.document.index('id="matrix"') :]
        self.assertIn('<th scope="row" class="row"><a href="#check-coverage">coverage</a></th>', matrix)

    def test_a_language_s_view_links_what_its_ecosystem_accepts_for_each_check(self) -> None:
        view = self.document[self.document.index('id="language-cpp"') :]
        self.assertIn(f'<a href="{SITE}docs/ecosystems/cpp.html"><strong>C++</strong></a>', view)
        self.assertIn(f'<a class="aside" href="{SITE}docs/ecosystems/cpp.html#coverage">what C++ accepts ↗</a>', view)

    def test_a_plugin_s_language_links_its_official_page_and_nothing_for_a_check(self) -> None:
        with mock.patch.object(html, "page_of", return_value=None), mock.patch.object(html, "link", return_value="u"):
            self.assertEqual(html._ecosystem_page("Crystal"), "u")
            self.assertIsNone(html._ecosystem_page("Crystal", "coverage"))
            self.assertEqual(html._accepts("Crystal", "coverage"), "")


# PROJECT, its CI running only an action the validator cannot read.
UNREAD = {
    **PROJECT,
    ".github/workflows/ci.yml": "on: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n      - uses: some-org/build-action@v1\n",
}


class UnreadStepLinkTests(unittest.TestCase):
    """An unread item's next step (upstream #586) links its file, and each check it hides links it."""

    analysis: ClassVar[Analysis]
    document: ClassVar[str]

    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as cache, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
            cls.analysis = dataclasses.replace(analysed(UNREAD), git=GIT)
        cls.document = html.render(cls.analysis)

    def _step(self) -> tuple[NextStep, Score]:
        """The unread item's step, and the score."""
        scored = self.analysis.score
        if scored is None:
            self.fail("the analysis has no score")
        (step,) = (step for step in scored.next_steps if step.unread)
        return step, scored

    def test_the_step_links_its_file_and_every_check_it_hides_links_the_step(self) -> None:
        step, scored = self._step()
        hero = self.document[self.document.index("<h3>Next steps</h3>") : self.document.index("All next steps")]
        url = f"https://github.com/o/r/blob/{'c' * 40}/.github/workflows/ci.yml#L7"
        self.assertIn(f'<a href="{url}">not read</a>', hero)
        hidden = {scored.check_of(place) for place in step.hides}
        self.assertGreater(len(hidden), 1)
        for check in hidden:
            with self.subTest(check=check):
                found = self.document[self.document.index(f'id="{check_id(check)}"') :]
                links = found[found.index('<p class="check-links">') : found.index("</p>", found.index("check-links"))]
                self.assertIn(f'<a href="#{step.id}">in Next steps ↑</a>', links)
                self.assertIn(f"Worth +{scored.worth(check):.1f}", links)

    def test_the_steps_table_names_the_item_and_where_it_is(self) -> None:
        step, _ = self._step()
        table = self.document[self.document.index('id="next"') :]
        row = table[table.index(f'id="{step.id}"') : table.index("</tr>", table.index(f'id="{step.id}"'))]
        self.assertIn(">not read<", row)
        self.assertIn(".github/workflows/ci.yml:7", row)
        self.assertIn("pass --fetch to read it", row)

    def test_every_link_inside_the_report_finds_its_target(self) -> None:
        targets = set(re.findall(r'href="#([^"]+)"', self.document))
        self.assertEqual(targets - set(re.findall(r' id="([^"]+)"', self.document)), set())

    def test_the_tui_shows_the_check_of_the_heaviest_slot_it_hides(self) -> None:
        step, scored = self._step()
        shown = [label for label, check in tui.step_entries(self.analysis) if check == scored.check_of(step.hides[0])]
        self.assertIn("not read [dim].github/workflows/ci.yml:7[/]", " ".join(shown))


class DetailLinkTests(unittest.TestCase):
    """A detail links the file and line from its own `file` and `line` (upstream #551 L2)."""

    def test_a_detail_with_a_file_and_line_links_them(self) -> None:
        found = Detail("`x` runs", file=".github/workflows/ci.yml", line=12)
        self.assertEqual(
            html.detail(found, GIT),
            '<code>x</code> runs <a class="aside" href="https://github.com/o/r/blob/'
            + "c" * 40
            + '/.github/workflows/ci.yml#L12">.github/workflows/ci.yml:12 ↗</a>',
        )

    def test_a_detail_with_a_file_alone_links_the_file(self) -> None:
        found = Detail("unpinned", file="ci.yml")
        self.assertIn(f'href="https://github.com/o/r/blob/{"c" * 40}/ci.yml">ci.yml ↗</a>', html.detail(found, GIT))

    def test_no_link_without_a_file_or_a_remote(self) -> None:
        self.assertEqual(html.detail(Detail("see ci.yml:3"), GIT), "see ci.yml:3")
        self.assertEqual(html.detail(Detail("a", file="ci.yml", line=3), Git()), "a")
        self.assertEqual(html.detail("see ci.yml:3", GIT), "see ci.yml:3")


if __name__ == "__main__":
    unittest.main()


class MarkdownTests(unittest.TestCase):
    """The Markdown (upstream #551 M2-M4): compact grid, table per unit when wide, folded findings, linked files.

    A summary is given when the report exceeds a comment's size."""

    def test_a_row_or_a_column_that_is_all_dashes_is_left_out(self) -> None:
        both = placed_report(cxx("a"), Placed(ecosystem="C++", unit=".", result=Result.passed("ok")))
        neither = Report(check=language_check("b", "Rust"), result=Result.passed("fine"))
        python = placed_report(cxx("c"), Placed(ecosystem="Python", unit="py", result=Result.skipped("n/a")))
        out = grid.render_grid([both, neither, python])
        self.assertIn(f"| Check | C++ in the root | Python in py |\n|---|---|---|\n| {linked('a')} | ✅ | — |\n", out)
        self.assertNotIn(linked("b"), out)

    def test_a_wide_grid_is_a_table_per_unit(self) -> None:
        places = [Placed(ecosystem="Python", unit=f"p{n}", result=Result.passed("ok")) for n in range(5)]
        places += [Placed(ecosystem="C++", unit=f"p{n}", result=Result.passed("ok")) for n in range(5)]
        out = grid.render_grid([placed_report(cxx("a"), *places)])
        self.assertIn(f"### In p0\n\n| Check | C++ | Python |\n|---|---|---|\n| {linked('a')} | ✅ | ✅ |\n", out)
        self.assertEqual(out.count("### In p"), 5)
        whole = [*places[:9], Placed(ecosystem="Rust", unit="", result=Result.failed("no"))]
        self.assertIn("### The whole project\n\n| Check | Rust |", grid.render_grid([placed_report(cxx("a"), *whole)]))

    def test_on_github_actions_a_detail_s_file_links_it_at_the_commit(self) -> None:
        environment = {
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_SHA": "f" * 40,
            "GITHUB_RUN_ID": "7",
        }
        where = grid.where_from(environment, Git(commit="a" * 40))
        self.assertEqual(where, grid.Where(git=Git(commit="f" * 40, web="https://github.com/o/r"), run=RUN))
        self.assertEqual(grid.where_from({}, GIT), grid.Where())
        self.assertEqual(grid.where_from({**environment, "GITHUB_RUN_ID": ""}, GIT).run, None)
        self.assertEqual(grid.where_from({**environment, "GITHUB_SHA": ""}, GIT).git.commit, "c" * 40)
        found = Detail("unpinned_x", file="ci.yml", line=3)
        url = f"https://github.com/o/r/blob/{'f' * 40}/ci.yml#L3"
        self.assertEqual(grid._detail(found, where.git), f"unpinned\\_x ([ci.yml:3]({url}))")
        self.assertEqual(grid._detail(Detail("a", file="ci.yml"), where.git), f"a ([ci.yml]({url[:-3]}))")
        self.assertEqual(grid._detail(Detail("a", file="ci.yml"), Git()), "a")

    def test_past_what_a_comment_holds_the_results_are_summed_up(self) -> None:
        many = [Report(check=universal(f"c{n}"), result=Result.failed("no", "x" * 1_000)) for n in range(70)]
        out = grid.render_grid(many, where=grid.Where(run=RUN))
        self.assertLess(len(out), grid.MOST_CHARACTERS)
        self.assertIn(f"too many for a comment: see the HTML report among [the run's artifacts]({RUN}).", out)
        self.assertIn(f"- ❌ {linked('c0')}: no\n", out)
        self.assertNotIn("x" * 1_000, out)
        self.assertNotIn("<details>", out)
        self.assertIn("see the HTML report (`--html`).", grid.render_grid(many))


RUN = "https://github.com/o/r/actions/runs/7"


async def _jump_from(branch: str) -> tuple[int, str, str]:
    """The TUI on a mixed project: the leaves under `branch`, the first one's label, and the page it shows."""
    from tests.test_views import _analysed_tui

    async with _analysed_tui() as (app, pilot):
        node = next(child for child in app.query_one("#nav").root.children if str(child.label) == branch)
        first = node.children[0]
        app.on_tree_node_selected(type("Selected", (), {"node": first})())
        await pilot.pause(0.05)
        shown = str(app.query_one("#pane").render())
        await pilot.press("q")
        return len(node.children), str(first.label), shown


@unittest.skipUnless(tui.available(), "textual is not installed")
class TuiJumpTests(unittest.TestCase):
    """The TUI's Next steps and Where points are lost list their entries, each showing its check (upstream #551 N9)."""

    def test_a_next_step_shows_its_check(self) -> None:
        count, label, shown = asyncio.run(_jump_from("Next steps"))
        self.assertGreater(count, 0)
        self.assertIn("Looks for: ", shown)
        self.assertIn(label.split()[1], shown.split("\n", 1)[0])

    def test_a_slot_that_loses_points_shows_its_check(self) -> None:
        count, label, shown = asyncio.run(_jump_from("Where points are lost"))
        self.assertGreater(count, 0)
        self.assertIn(label.split()[1], shown.split("\n", 1)[0])


class TuiEntryTests(unittest.TestCase):
    def test_a_check_s_page_says_where_the_checks_page_explains_it(self) -> None:
        report = next(found for found in analysed().reports if found.check.name == "coverage")
        self.assertIn(f"What it means, and how to fix it: {checks_url('coverage')}", tui.report_page(report))

    def test_the_entries_say_the_points_the_check_and_where(self) -> None:
        analysis = analysed()
        steps, lost = tui.step_entries(analysis), tui.lost_entries(analysis)
        scored = analysis.score
        if scored is None:
            self.fail("the analysis has no score")
        self.assertEqual([check for _, check in steps], [step.check for step in scored.next_steps])
        self.assertTrue(any("[dim]C++[/]" in label for label, _ in steps))
        self.assertTrue(lost and all(label.startswith("[red]-") for label, _ in lost))
        kinds = tui.step_entries(dataclasses.replace(analysis, score=each_kind_of_step()))
        self.assertEqual(
            kinds,
            [
                ("[green]+33.3[/] not read [dim]ci.yml:7[/]", "tests-run"),
                ("[green]+33.3[/] coverage [dim]C++ in lib[/]", "coverage"),
                ("[green]+25.0[/] fuzz-testing [dim]C++[/]", "fuzz-testing"),
                ("[green]+8.3[/] license", "license"),
            ],
        )
        unscored = dataclasses.replace(analysis, score=None)
        self.assertEqual((tui.step_entries(unscored), tui.lost_entries(unscored)), ([], []))


class SitePageTests(unittest.TestCase):
    """The documentation site (upstream #551 L4, D3): navigation, page contents, and links kept on the site read."""

    SITE = build_site.Site(repository="owner/name", ref="main", revision="0" * 40)

    def render(self, source: str, page: str = "docs/x.html") -> str:
        return build_site.render_page(source, page, self.SITE, "2026-12-02")

    def test_the_navigation_holds_the_score_the_checks_and_the_browser_page(self) -> None:
        page = self.render("# X\n")
        for target in ("../docs/score.html", "../docs/checks.html", "../docs/usage.html", "../app/index.html"):
            self.assertIn(f'href="{target}"', page)
        self.assertIn('<script src="../site.js"></script>', page)

    def test_a_long_page_opens_with_its_contents_and_each_section_links_itself(self) -> None:
        long = "# Long\n\nIntro.\n\n" + "".join(f"## Part {n}\n\nText.\n\n" for n in range(4))
        page = self.render(long)
        self.assertIn('</h1><nav class="contents" aria-label="On this page"><strong>On this page</strong>', page)
        self.assertIn('<a href="#part-3">Part 3</a>', page)
        self.assertIn('<a class="headerlink" href="#part-0" title="Link to this section">#</a>', page)
        self.assertNotIn('class="contents"', self.render("# Short\n\n## One\n\nText.\n"))
        self.assertTrue(self.render("## A\n\n## B\n\n## C\n\n## D\n\n## E\n").count('class="contents"') == 1)

    def test_a_link_to_the_published_site_stays_on_the_site_it_is_read_on(self) -> None:
        source = (
            f"# X\n\n[c]({SITE}docs/checks.html#check-coverage) [home]({SITE}) [app]({SITE}app/) "
            "[fork](https://owner.github.io/name/docs/score.html)\n"
        )
        page = self.render(source)
        self.assertIn('href="../docs/checks.html#check-coverage"', page)
        self.assertIn('href="../index.html"', page)
        self.assertIn('href="../app/index.html"', page)
        self.assertIn('href="../docs/score.html"', page)
        self.assertIn('href="docs/score.html"', self.render(f"# X\n\n[s]({SITE}docs/score.html)\n", "index.html"))

    def test_the_project_reports_readme_is_a_page_of_the_site(self) -> None:
        self.assertIn("project_reports/README.html", build_site.pages(build_site.ROOT))


class ProjectReportNavigationTests(unittest.TestCase):
    """A project's page links each gate to the full report and the Checks page (L3), and both link back (N8)."""

    def test_a_gate_links_its_place_in_the_full_report_and_what_it_means(self) -> None:
        slot = {"check": "coverage", "ecosystem": "C++", "unit": ".", "place": "check-coverage--cpp--root"}
        linked = site.gate_link("../reports/o--r.html")(slot)
        self.assertEqual(
            linked,
            '<a href="../reports/o--r.html#check-coverage--cpp--root"><code>coverage</code></a> '
            f'<a class="aside" href="{checks_url("coverage")}">what it means ↗</a>',
        )
        old = {"check": "coverage", "ecosystem": "C++", "unit": "."}  # a night recorded before the slots held a place
        self.assertIn("#check-coverage--cpp--root", site.gate_link("r.html")(old))
        self.assertTrue(site.gate_link(None)(slot).startswith("<code>coverage</code> <a"))

    def test_a_breadcrumb_leads_back(self) -> None:
        self.assertEqual(
            site.breadcrumb(("../index.html", "Project reports"), ("", "o/r")),
            '<nav class="breadcrumb" aria-label="Breadcrumb"><a href="../index.html">Project reports</a> &rsaquo; '
            '<span aria-current="page">o/r</span></nav>',
        )

    def test_the_full_report_leads_back_to_the_project_s_page_and_the_index(self) -> None:
        kept = site.with_way_back("<body><main><p>report</p></main><main></main></body>", "o/r")
        self.assertIn('<main><nav class="breadcrumb wrap" aria-label="Breadcrumb"><a href="../index.html">', kept)
        self.assertIn('<a href="../projects/o--r.html">o/r</a> &rsaquo; <span aria-current="page">Full report', kept)
        self.assertEqual(kept.count("breadcrumb"), 1)
        self.assertEqual(site.with_way_back("<p>old</p>", "o/r"), "<p>old</p>")
