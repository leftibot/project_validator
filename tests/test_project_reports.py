"""The project reports (upstream #295, #455): manifest, entry checks, and the pages built from nightly results.

Nothing here fetches: projects are made on the spot and GitHub's answers are passed in.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import math
import re
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from project_reports import SEED, Entry, ManifestError, by_name, entries, parse, reference_names
from project_reports.__main__ import PREVIEW_MARKER, check, main
from project_reports.evaluation import REPORT, evaluate, failed, fetch, remote_head, write
from project_reports.history import changed_since, movement, points_since, read_history, record
from project_reports.rules import LANGUAGES, MOST_KB, Repository, changed, duplicates, problems
from project_reports.site import badge, build, size, sparkline
from project_validator.cli import JSON_FORMATS
from project_validator.core import Context, ExtractionError
from project_validator.score import SCORE_VERSION
from tests.support import FIXTURES
from tests.test_output_schemas import assert_conforms

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

NOW = datetime(2026, 11, 18, 3, 17, tzinfo=UTC)

PUBLIC = Repository(found=True, license="MIT", size_kb=1000)
ENTRY = Entry(name="owner/repo", language="Rust", consent="https://github.com/owner/repo/issues/1")


class ManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entries = entries()

    def test_the_reports_are_the_reference_projects(self) -> None:
        """The site reports on the projects the release is judged by, and only those (#971)."""
        self.assertEqual({entry.name for entry in self.entries}, reference_names())
        self.assertLessEqual({entry.language for entry in self.entries}, LANGUAGES)

    def test_compiler_explorer_is_the_typescript_seed(self) -> None:
        (entry,) = by_name(["compiler-explorer/compiler-explorer"], self.entries)
        self.assertEqual(entry.language, "TypeScript")

    def test_every_entry_is_well_formed_and_listed_once(self) -> None:
        self.assertEqual(duplicates(self.entries), [])
        for entry in self.entries:
            with self.subTest(entry=entry.name):
                self.assertEqual(problems(entry, PUBLIC), [])

    def test_every_entry_beyond_the_seeds_links_to_its_consent(self) -> None:
        for entry in self.entries:
            with self.subTest(entry=entry.name):
                self.assertTrue(entry.seed or entry.consent.startswith("https://github.com/"), entry.consent)

    def test_every_entry_declares_its_kind(self) -> None:
        text = (Path(__file__).resolve().parent.parent / "project_reports" / "projects.toml").read_text(
            encoding="utf-8"
        )
        self.assertEqual(text.count("\nkind = "), len(self.entries))

    def test_entries_are_sorted_by_language(self) -> None:
        languages = [entry.language.lower() for entry in self.entries]
        self.assertEqual(languages, sorted(languages))


class ParseTests(unittest.TestCase):
    def test_every_field(self) -> None:
        (entry,) = parse(
            '[[project]]\nname = "o/r"\nlanguage = "Go"\nkind = "tool"\nconsent = "seed"\nbranch = "dev"\n'
            'auxiliary = ["scripts/"]\nexclude = ["testdata"]\nlicense = "MIT"\n'
        )
        self.assertEqual(
            entry,
            Entry(
                name="o/r",
                language="Go",
                kind="tool",
                consent=SEED,
                branch="dev",
                auxiliary=("scripts/",),
                exclude=("testdata",),
                license="MIT",
            ),
        )
        self.assertEqual((entry.slug, entry.url), ("o--r", "https://github.com/o/r"))

    def test_an_empty_manifest_lists_nothing(self) -> None:
        self.assertEqual(parse(""), [])

    def test_mistakes_are_named(self) -> None:
        cases = {
            '[[project]]\nname = "o/r"\nlanguage = "Go"\nkind = "tool"\n': "o/r: missing consent",
            '[[project]]\nname = "o/r"\nlanguage = "Go"\nconsent = "seed"\n': "o/r: missing kind",
            '[[project]]\nname = "o/r"\nlanguage = "Go"\nkind = "tool"\nconsent = "seed"\nbranches = "x"\n': (
                "unknown field branches"
            ),
            '[[project]]\nname = "o/r"\nlanguage = "Go"\nkind = "tool"\nconsent = "seed"\nexclude = "x"\n': (
                "expected a list"
            ),
            "[[project]\n": "does not parse",
        }
        for text, message in cases.items():
            with self.subTest(text=text), self.assertRaises(ManifestError) as raised:
                parse(text)
            self.assertIn(message, str(raised.exception))

    def test_a_lenient_read_takes_a_missing_kind_as_a_library(self) -> None:
        (entry,) = parse('[[project]]\nname = "o/r"\nlanguage = "Go"\nconsent = "seed"\n', lenient=True)
        self.assertEqual(entry.kind, "library")
        with self.assertRaises(ManifestError):
            parse('[[project]]\nname = "o/r"\nkind = "tool"\nconsent = "seed"\n', lenient=True)

    def test_by_name_needs_every_name_listed(self) -> None:
        with self.assertRaisesRegex(KeyError, "not in the project reports: x/y"):
            by_name(["x/y"], [ENTRY])


class EntryRuleTests(unittest.TestCase):
    def test_a_public_licensed_repository_with_consent_may_join(self) -> None:
        self.assertEqual(problems(ENTRY, PUBLIC), [])

    def test_each_rule(self) -> None:
        cases = [
            (Entry(name="not a name", language="Rust", consent=SEED), PUBLIC, "is not a GitHub owner/repo"),
            (Entry(name="o/r", language="Klingon", consent=SEED), PUBLIC, "`Klingon` is not a known language"),
            (Entry(name="o/r", language="Rust", consent="yes please"), PUBLIC, "`consent` must link"),
            (
                Entry(name="o/r", language="Rust", kind="gadget", consent=SEED),
                PUBLIC,
                "`gadget` is not a kind: library, application or tool",
            ),
            (ENTRY, Repository(found=False), "is not a public repository"),
            (ENTRY, Repository(found=True, private=True), "is not a public repository"),
            (ENTRY, Repository(found=True, archived=True, license="MIT"), "is archived"),
            (ENTRY, Repository(found=True, license="NOASSERTION"), "licence (NOASSERTION) is not"),
            (ENTRY, Repository(found=True, license=None), "licence (none) is not"),
            (ENTRY, Repository(found=True, license="MIT", size_kb=MOST_KB + 1), "more than the 2000 MB limit"),
        ]
        for entry, repository, message in cases:
            with self.subTest(message=message):
                found = problems(entry, repository)
                self.assertEqual(len(found), 1, found)
                self.assertIn(message, found[0])

    def test_a_missing_repository_is_not_checked_further(self) -> None:
        unlisted = Entry(name="o/r", language="?", kind="?", consent="x")
        self.assertEqual(len(problems(unlisted, Repository(found=False))), 4)

    def test_a_reference_project_needs_no_osi_licence(self) -> None:
        """The maintainer chose the reference projects: travels has no licence, EnergyPlus its own (#971)."""
        for licence in (None, "NOASSERTION"):
            unlicensed = Repository(found=True, license=licence)
            with self.subTest(licence=licence):
                self.assertEqual(problems(ENTRY, unlicensed, reference=True), [])
                self.assertEqual(len(problems(ENTRY, unlicensed)), 1)
        archived = Repository(found=True, archived=True)
        self.assertEqual(len(problems(ENTRY, archived, reference=True)), 1)

    def test_an_entry_names_its_licence_when_github_can_not_tell(self) -> None:
        named = Entry(name="o/r", language="Rust", consent=SEED, license="MPL-2.0")
        self.assertEqual(problems(named, Repository(found=True, license="NOASSERTION")), [])
        self.assertTrue(problems(Entry(name="o/r", language="Rust", consent=SEED, license="WTFPL"), PUBLIC))

    def test_duplicates_ignore_case(self) -> None:
        self.assertEqual(duplicates([ENTRY, Entry(name="Owner/Repo", language="Go", consent=SEED)]), ["owner/repo"])

    def test_changed_entries_are_the_new_and_the_edited(self) -> None:
        edited = Entry(name="owner/repo", language="Go", consent=SEED)
        new = Entry(name="new/one", language="Go", consent=SEED)
        other = Entry(name="same/one", language="Go", consent=SEED)
        self.assertEqual(changed([ENTRY, other], [edited, other, new]), [edited, new])


@contextlib.contextmanager
def _directory() -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as name:
        yield Path(name)


def _git(directory: Path, *arguments: str) -> str:
    return subprocess.run(  # noqa: S603 - argv list, no shell
        # Git from PATH.
        ["git", "-C", str(directory), "-c", "user.name=t", "-c", "user.email=t@t", *arguments],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _result(name: str, percent: float, **extra: object) -> dict[str, object]:
    """A night's result, scored `percent`, as `evaluate` writes it."""
    cells = extra.pop("cells", [])
    return {
        "name": name,
        "language": extra.pop("language", "Rust"),
        "commit": extra.pop("commit", "a" * 40),
        "validator": "v" * 40,
        "evaluated": "2026-11-18T03:17:00Z",
        "lines": extra.pop("lines", 1_200),
        "score": {
            "version": SCORE_VERSION,
            "percent": percent,
            "filled": 3,
            "slots": 4,
            "summary": extra.pop("summary", f"{math.floor(percent)}% · 3 of 4 gates in place"),
            "cells": cells,
            "next_steps": extra.pop("next_steps", []),
        },
        **extra,
    }


def _product_lines(root: Path) -> int:
    """The product's lines of code in `root`, as the validator counts them (formats and tests apart)."""
    from project_validator.facts.structure import SourceFile
    from tests.support import make_context

    context = make_context(root)
    languages = context.structure.languages
    found = context.facts.of(SourceFile)
    return sum(source.lines for source in found if source.role == "product" and source.language in languages)


def _line(date: str, commit: str, percent: float) -> dict[str, object]:
    """A night's history line."""
    numbers = {"version": SCORE_VERSION, "percent": percent, "filled": 3, "slots": 4}
    return {"date": date, "commit": commit, "validator": "v" * 40, **numbers}


def _step(**overrides: object) -> dict[str, object]:
    """A next step as in the score's JSON: the coverage slot unless overridden."""
    defaults: dict[str, object] = {"check": "coverage", "ecosystem": "", "unit": "", "tier": "project"}
    defaults |= {"status": "FAIL", "points": 1.0}
    return defaults | overrides


def _cell(check: str, *tools: str) -> dict[str, object]:
    return {
        "check": check,
        "ecosystem": "Rust",
        "unit": ".",
        "tier": "core",
        "status": "PASS",
        "tools": list(tools),
        "weight": 1.0,
        "filled": 1.0,
        "extra": 0,
    }


class EvaluationTests(unittest.TestCase):
    ENTRY = Entry(name="o/well", language="Python", consent=SEED)

    def test_a_project_is_scored_with_every_check(self) -> None:
        with _directory() as root:
            shutil.copytree(FIXTURES / "well_configured_python", root / "p")
            result = evaluate(self.ENTRY, root / "p", commit="c" * 40, validator="v" * 40, now=NOW)
        self.assertEqual(
            {key: result[key] for key in ("name", "language", "seed", "commit", "validator", "evaluated", "unknowns")},
            {
                "name": "o/well",
                "language": "Python",
                "seed": True,
                "commit": "c" * 40,
                "validator": "v" * 40,
                "evaluated": "2026-11-18T03:17:00Z",
                "unknowns": 0,
            },
        )
        scored, checks = result["score"], result["checks"]
        if not isinstance(scored, dict) or not isinstance(checks, list):
            self.fail(result)
        self.assertEqual(scored["version"], SCORE_VERSION)
        self.assertGreater(scored["percent"], 0)
        self.assertNotIn("level", scored)
        self.assertIn({"check": "license", "status": "PASS", "message": "the project is licensed under MIT"}, checks)
        self.assertNotIn("error", result)
        self.assertEqual(result["kind"], "library")
        self.assertEqual(result["lines"], _product_lines(FIXTURES / "well_configured_python"))

    def test_the_full_html_report_is_written_beside_the_result(self) -> None:
        with _directory() as root:
            shutil.copytree(FIXTURES / "well_configured_python", root / "p")
            result = evaluate(self.ENTRY, root / "p", commit="c" * 40, validator="v" * 40, now=NOW)
            self.assertTrue(str(result[REPORT]).startswith("<!DOCTYPE html>"))
            path = write(result, root / "out")
            self.assertNotIn(REPORT, json.loads(path.read_text()))
            self.assertIn("project_validator", path.with_suffix(".html").read_text())
            self.assertFalse(write(failed(self.ENTRY, "x", validator="v"), root / "bare").with_suffix(".html").exists())

    def test_the_entry_s_auxiliary_and_exclude_reach_the_validator(self) -> None:
        with _directory() as root:
            shutil.copytree(FIXTURES / "well_configured_python", root / "p")
            # Examples in the product's language, so naming them auxiliary changes the score.
            shutil.copytree(FIXTURES / "bare_python", root / "p" / "examples" / "py")
            (root / "p" / "examples" / "py" / "broken.json").write_text("{\n")
            # Product Python, which the fixture lacks; otherwise the language weighs the floor and examples outweigh it.
            (root / "p" / "src" / "app").mkdir(parents=True)
            (root / "p" / "src" / "app" / "core.py").write_text("x = 1\n" * 200)
            percents = {}
            for label, entry in (
                ("plain", self.ENTRY),
                ("auxiliary", Entry(name="o/well", language="Python", consent=SEED, auxiliary=("example",))),
                ("excluded", Entry(name="o/well", language="Python", consent=SEED, exclude=("examples",))),
            ):
                scored = evaluate(entry, root / "p", commit="c", validator="v")["score"]
                if not isinstance(scored, dict):
                    self.fail(scored)
                percents[label] = scored["percent"]
        self.assertLess(percents["plain"], percents["auxiliary"])
        self.assertLess(percents["auxiliary"], percents["excluded"])

    def test_an_extraction_failure_is_recorded_without_the_checkout_s_path(self) -> None:
        with _directory() as root:
            shutil.copytree(FIXTURES / "well_configured_python", root / "p")
            broken = ExtractionError("facts", ValueError(f"{(root / 'p').resolve()}/setup.cfg broke"))
            with mock.patch.object(Context, "extraction_error", new_callable=mock.PropertyMock, return_value=broken):
                result = evaluate(self.ENTRY, root / "p", commit="c", validator="v")
        self.assertIn("<checkout>/setup.cfg broke", str(result["error"]))
        self.assertNotIn(str(root), str(result["error"]))

    def test_a_project_that_can_not_be_fetched_is_unscored_with_why(self) -> None:
        self.assertEqual(
            failed(self.ENTRY, "git fetch failed: no such repository", validator="v", now=NOW),
            {
                "name": "o/well",
                "language": "Python",
                "kind": "library",
                "seed": True,
                "validator": "v",
                "evaluated": "2026-11-18T03:17:00Z",
                "error": "git fetch failed: no such repository",
            },
        )

    def test_results_are_written_by_slug(self) -> None:
        with _directory() as out:
            path = write({"name": "o/r", "b": 1, "a": "é"}, out / "results")
            self.assertEqual(path.name, "o--r.json")
            self.assertEqual(path.read_text(encoding="utf-8"), '{\n  "a": "é",\n  "b": 1,\n  "name": "o/r"\n}\n')


@unittest.skipUnless(shutil.which("git"), "needs git")
class FetchTests(unittest.TestCase):
    def test_the_head_of_the_branch_is_fetched_and_refetched(self) -> None:
        with _directory() as root:
            upstream = root / "upstream"
            upstream.mkdir()
            _git(upstream, "init", "--quiet", "-b", "main")
            (upstream / "a.txt").write_text("one\n")
            _git(upstream, "add", ".")
            _git(upstream, "commit", "--quiet", "-m", "one")
            first = _git(upstream, "rev-parse", "HEAD")
            entry = Entry(name="o/r", language="Go", consent=SEED)
            directory, commit = fetch(entry, root / "cache", url=upstream.as_uri())
            self.assertEqual((commit, (directory / "a.txt").read_text()), (first, "one\n"))
            (upstream / "a.txt").write_text("two\n")
            _git(upstream, "commit", "--quiet", "-am", "two")
            (directory / "stray.txt").write_text("left by an earlier run\n")
            directory, commit = fetch(entry, root / "cache", url=upstream.as_uri())
            self.assertEqual(
                (commit, (directory / "a.txt").read_text()), (_git(upstream, "rev-parse", "HEAD"), "two\n")
            )
            self.assertFalse((directory / "stray.txt").exists())

    def test_a_named_branch_and_a_missing_repository(self) -> None:
        with _directory() as root:
            upstream = root / "upstream"
            upstream.mkdir()
            _git(upstream, "init", "--quiet", "-b", "main")
            _git(upstream, "commit", "--quiet", "--allow-empty", "-m", "main")
            _git(upstream, "checkout", "--quiet", "-b", "dev")
            (upstream / "dev.txt").write_text("dev\n")
            _git(upstream, "add", ".")
            _git(upstream, "commit", "--quiet", "-m", "dev")
            _git(upstream, "checkout", "--quiet", "main")
            entry = Entry(name="o/r", language="Go", consent=SEED, branch="dev")
            directory, _ = fetch(entry, root / "cache", url=upstream.as_uri())
            self.assertTrue((directory / "dev.txt").is_file())
            with self.assertRaisesRegex(RuntimeError, "^o/gone: git fetch failed: "):
                fetch(Entry(name="o/gone", language="Go", consent=SEED), root / "cache", url=(root / "no").as_uri())


class HistoryTests(unittest.TestCase):
    def _night(self, data: Path, date: str, *results: dict[str, object]) -> list[str]:
        with _directory() as results_directory:
            for result in results:
                write(result, results_directory)
            return record(results_directory, data, date)

    def test_each_night_is_one_history_line_and_the_last_becomes_previous(self) -> None:
        with _directory() as data:
            self.assertEqual(self._night(data, "2026-11-17", _result("o/r", 50)), ["o/r"])
            self.assertFalse((data / "previous" / "o--r.json").exists())
            self._night(data, "2026-11-18", _result("o/r", 75, commit="b" * 40))
            history = read_history(data / "history" / "o--r.jsonl")
            self.assertEqual(history, [_line("2026-11-17", "a" * 40, 50), _line("2026-11-18", "b" * 40, 75)])
            previous = json.loads((data / "previous" / "o--r.json").read_text())
            self.assertEqual(previous["score"]["percent"], 50)
            self.assertEqual(json.loads((data / "latest" / "o--r.json").read_text())["score"]["percent"], 75)

    def test_a_rerun_of_a_night_replaces_it(self) -> None:
        with _directory() as data:
            self._night(data, "2026-11-17", _result("o/r", 50))
            self._night(data, "2026-11-18", _result("o/r", 60))
            self._night(data, "2026-11-18", _result("o/r", 70))
            history = read_history(data / "history" / "o--r.jsonl")
            self.assertEqual([line["percent"] for line in history], [50, 70])
            self.assertEqual(json.loads((data / "previous" / "o--r.json").read_text())["score"]["percent"], 50)

    def test_the_latest_report_alone_is_kept(self) -> None:
        with _directory() as data:
            with _directory() as results:
                write({**_result("o/r", 50), REPORT: "<!DOCTYPE html>night one"}, results)
                record(results, data, "2026-11-17")
            self.assertEqual((data / "reports" / "o--r.html").read_text(), "<!DOCTYPE html>night one")
            self._night(data, "2026-11-18", _result("o/r", 50))
            self.assertFalse((data / "reports" / "o--r.html").exists())

    def test_an_unscored_night_is_kept(self) -> None:
        with _directory() as data:
            self._night(data, "2026-11-18", failed(EvaluationTests.ENTRY, "gone", validator="v"))
            (line,) = read_history(data / "history" / "o--well.jsonl")
            self.assertIsNone(line["percent"])
            self.assertNotIn("level", line)

    def test_a_missing_history_is_empty(self) -> None:
        self.assertEqual(read_history(Path("/nonexistent/history.jsonl")), [])


class MovementTests(unittest.TestCase):
    def test_tools_that_arrived_or_left_and_the_numbers(self) -> None:
        before = _result("o/r", 50, cells=[_cell("static-analysis", "clippy"), _cell("coverage", "grcov")])
        after = _result("o/r", 62.5, commit="b" * 40, cells=[_cell("static-analysis", "clippy", "cargo-deny")])
        self.assertEqual(
            movement(before, after),
            ["+cargo-deny (static-analysis)", "-grcov (coverage)", "+12.5 points"],
        )

    def test_a_change_without_a_new_commit_is_the_validator_s(self) -> None:
        self.assertEqual(
            movement(_result("o/r", 50), _result("o/r", 40)),
            ["-10.0 points", "same commit: the validator changed"],
        )

    def test_no_change_and_a_first_night(self) -> None:
        self.assertEqual(movement(_result("o/r", 50), _result("o/r", 50)), [])
        self.assertEqual(movement(None, _result("o/r", 50)), ["first report"])
        self.assertEqual(movement(failed(EvaluationTests.ENTRY, "x", validator="v"), _result("o/r", 50)), [])


class PointsSinceTests(unittest.TestCase):
    """The index's "since the last report" sort key: the project's change in points."""

    def test_the_change_of_the_percent_and_none_without_two_scores(self) -> None:
        self.assertEqual(points_since(_result("o/r", 50), _result("o/r", 62.5)), 12.5)
        self.assertEqual(points_since(_result("o/r", 50), _result("o/r", 40)), -10.0)
        self.assertIsNone(points_since(None, _result("o/r", 50)))
        self.assertIsNone(points_since(failed(EvaluationTests.ENTRY, "x", validator="v"), _result("o/r", 50)))


class EarlierScoreVersionTests(unittest.TestCase):
    """A night scored by an earlier score version is not compared or shown as this version's."""

    OLD = _result("o/old", 0) | {"score": {"version": "0", "completeness": 0.47, "depth": 50, "level": 0}}

    def test_it_moves_nothing(self) -> None:
        self.assertEqual(movement(self.OLD, _result("o/old", 50)), [])
        self.assertIsNone(points_since(self.OLD, _result("o/old", 50)))

    def test_the_index_and_its_page_say_it_awaits_tonight(self) -> None:
        with _directory() as data:
            with _directory() as results:
                write(self.OLD, results)
                record(results, data, "2026-11-18")
            pages, files = build((Entry(name="o/old", language="Rust", consent=SEED),), data, "https://o.github.io/p/")
        self.assertIn("Not scored tonight: scored by score version 0", pages["project-reports/projects/o--old.html"])
        self.assertIn('<span class="muted">-</span>', pages["project-reports/index.html"])
        self.assertEqual(json.loads(files["project-reports/badges/o--old.json"])["message"], "error")

    def test_its_night_is_left_out_of_the_history_drawn(self) -> None:
        entry = Entry(name="o/old", language="Rust", consent=SEED)
        with _directory() as data:
            for date, result in (
                ("2026-11-17", self.OLD | {"score": {"version": "0", "percent": 5}}),
                ("2026-11-18", _result("o/old", 50)),
            ):
                with _directory() as results:
                    write(result, results)
                    record(results, data, date)
            pages, _ = build((entry,), data, "https://o.github.io/p/")
        self.assertIn("The history starts after a second night.", pages["project-reports/projects/o--old.html"])


class SiteTests(unittest.TestCase):
    LISTED = (
        Entry(name="o/first", language="Rust", consent=SEED),
        Entry(name="o/second", language="Go", kind="tool", consent="https://example.org/ok"),
        Entry(name="o/broken", language="Go", consent=SEED),
    )

    # o/first's second night: up 25 points, a new commit, two checks judged with --allow-unknown.
    FIRST = _result(
        "o/first",
        75,
        commit="b" * 40,
        seed=True,
        unknowns=2,
        cells=[_cell("static-analysis", "clippy | lint")],
        next_steps=[_step(check="fuzz-testing", ecosystem="Rust", unit=".", tier="core", status="WARN", points=6.25)],
    )

    def _data(self, data: Path) -> None:
        second = _result("o/second", 50, language="Go", lines=250_000)
        with _directory() as results:
            write(_result("o/first", 50), results)
            write(second, results)
            record(results, data, "2026-11-17")
        with _directory() as results:
            write(self.FIRST, results)
            write(second, results)
            write(failed(self.LISTED[2], "git fetch failed", validator="v"), results)
            write(_result("gone/away", 100), results)  # recorded once, since removed from the list
            record(results, data, "2026-11-18")

    def test_before_the_first_night_the_index_lists_the_projects(self) -> None:
        pages, files = build(self.LISTED, None, "https://o.github.io/p/")
        self.assertEqual(set(pages), {"project-reports/index.html"})
        self.assertIn("No nightly results yet", pages["project-reports/index.html"])
        self.assertIn(
            '<a href="https://github.com/o/first"><strong>o/first</strong></a>', pages["project-reports/index.html"]
        )
        self.assertIn("[how the score works](../docs/score.md)", pages["project-reports/index.html"])
        self.assertIn("(../project_reports/README.md)", pages["project-reports/index.html"])
        self.assertEqual(set(files), {"project-reports/data/latest.json"})
        self.assertEqual(
            json.loads(files["project-reports/data/latest.json"]),
            {"format": "project-reports", "version": JSON_FORMATS["project-reports"], "project-reports": []},
        )

    def test_the_index_lists_every_listed_project_by_name(self) -> None:
        """A directory of reports, not a ranking (upstream #455): sorted by name, with no position column."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        listing = pages["project-reports/index.html"]
        self.assertTrue(listing.startswith("# Project reports\n"))
        rows = re.findall(r"<tr data-language=.*?</tr>", listing)
        self.assertEqual(
            # Every row holds a <strong>.
            [re.search(r"<strong>(.*?)</strong>", row).group(1) for row in rows],  # type: ignore[union-attr]
            ["o/broken", "o/first", "o/second"],
        )
        broken, first, second = rows
        self.assertNotIn('class="rank"', listing)
        self.assertIn('href="projects/o--first.html"', first)
        self.assertIn('<span class="chip">seed</span>', first)
        self.assertIn("<strong>75%</strong>", first)
        self.assertNotIn("Level", first)
        self.assertIn("+clippy | lint (static-analysis), +25.0 points", first)
        self.assertIn('<td data-sort="25.0">', first)
        self.assertIn('data-language="Go"', second)
        self.assertIn('error</span> <span class="muted">git fetch failed', broken)
        self.assertNotIn("gone/away", listing)
        self.assertIn(
            '<button type="button" class="tab" data-filter="language" data-value="Go" aria-pressed="false">Go '
            '<span class="n">2</span></button>',
            listing,
        )

    def test_the_filters_are_toggle_buttons_in_named_groups(self) -> None:
        """Filter rows are named groups of pressed buttons, not tabs, since no panel follows (upstream #467)."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        listing = pages["project-reports/index.html"]
        self.assertNotIn("tablist", listing)
        groups = re.findall(r'<div class="tabs" role="group" aria-label="([^"]+)">(.*?)</div>', listing)
        self.assertEqual([label for label, _ in groups], ["Filter by language", "Filter by kind", "Filter by size"])
        for _, buttons in groups:
            self.assertEqual(re.findall(r'aria-pressed="(\w+)"', buttons)[0], "true")
            self.assertNotIn("true", re.findall(r'aria-pressed="(\w+)"', buttons)[1:])
        self.assertNotIn("<script>", listing)  # the site's script presses them (views/assets/site.js)
        self.assertIn('<caption class="sr-only">Every project\'s report</caption>', listing)

    def test_every_column_sorts_and_the_name_first(self) -> None:
        """Every column can be sorted (upstream #455): the numbers by their values, the rest by their text."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        listing = pages["project-reports/index.html"]
        headers = re.findall(
            r'<th scope="col" data-type="(\w+)"( aria-sort="ascending")?><button type="button">(.*?)</button>', listing
        )
        self.assertEqual(
            [(kind, label) for kind, _, label in headers],
            [
                ("text", "Project"),
                ("text", "Language"),
                ("text", "Kind"),
                ("number", "Size"),
                ("number", "Score"),
                ("number", "Since the last report"),
            ],
        )
        self.assertEqual([label for _, sorted_by, label in headers if sorted_by], ["Project"])
        rows = re.findall(r"<tr data-language=.*?</tr>", listing)
        self.assertIn('<td data-sort="1200">small', rows[1])
        self.assertIn('<td data-sort="75.0"><div class="scorebar">', rows[1])
        self.assertIn('<td data-sort="25.0">', rows[1])
        self.assertIn('<td data-sort="-1">', rows[0])  # never scored: below every score

    def test_no_page_ranks_the_projects(self) -> None:
        """No page says "board" or "rank" (upstream #455)."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        for path, page in pages.items():
            text = re.sub(r"<[^>]+>", " ", page)  # what a reader sees, not class names
            with self.subTest(path=path):
                self.assertIsNone(re.search(r"(?i)board|\brank", text))

    def test_the_index_filters_by_kind_and_size(self) -> None:
        """A tab per kind and per size filters the index (upstream #295, decision 8), and each row says which it is."""
        with _directory() as data:
            self._data(data)
            pages, files = build(self.LISTED, data, "https://o.github.io/p/")
        listing = pages["project-reports/index.html"]
        rows = re.findall(r"<tr data-language=.*?</tr>", listing)
        self.assertIn('data-kind="library" data-size="small"', rows[1])
        self.assertIn('<td>library</td><td data-sort="1200">small <span class="muted">1,200 lines</span></td>', rows[1])
        self.assertIn('data-kind="tool" data-size="large"', rows[2])
        self.assertIn('large <span class="muted">250,000 lines</span>', rows[2])
        self.assertIn('data-kind="library" data-size=""', rows[0])  # never scored: no size
        for tab in (
            '<button type="button" class="tab" data-filter="kind" data-value="tool" aria-pressed="false">tool '
            '<span class="n">1</span></button>',
            '<button type="button" class="tab" data-filter="size" data-value="large" aria-pressed="false">large '
            '<span class="n">1</span></button>',
        ):
            self.assertIn(tab, listing)
        latest = json.loads(files["project-reports/data/latest.json"])["project-reports"]
        self.assertEqual({row["name"]: (row["kind"], row["size"]) for row in latest}["o/second"], ("tool", "large"))

    def test_sizes(self) -> None:
        sizes = [size(lines) for lines in (0, 9_999, 10_000, 99_999, 100_000)]
        self.assertEqual(sizes, ["small", "small", "medium", "medium", "large"])
        self.assertEqual(size(None), "")

    def test_a_project_page(self) -> None:
        with _directory() as data:
            self._data(data)
            pages, files = build(self.LISTED, data, "https://o.github.io/p/")
        page = pages["project-reports/projects/o--first.html"]
        self.assertTrue(page.startswith("# o/first\n"))
        for expected in (
            "a seed, awaiting a maintainer's confirmation",
            f'commit <a href="https://github.com/o/first/commit/{"b" * 40}"><code>bbbbbbbbbbbb</code></a>',
            f"score version {SCORE_VERSION}",
            "2 checks judged by what could be read",
            '<span class="chip">3 of 4 gates in place</span>',
            "<svg ",
            '<td><code>fuzz-testing</code> <a class="aside" href="',
            "+6.2</strong>",
            '<span class="tool">clippy | lint</span>',
            "1.0 of 1.0",
            "https://img.shields.io/endpoint?url=https://o.github.io/p/project-reports/badges/o--first.json",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, page)
        self.assertNotIn("the full report", page)
        self.assertIn("Not scored tonight: git fetch failed", pages["project-reports/projects/o--broken.html"])
        self.assertIn("Every quality gate that applies is in place.", pages["project-reports/projects/o--second.html"])
        self.assertEqual(
            json.loads(files["project-reports/badges/o--first.json"]),
            {"schemaVersion": 1, "label": "project_validator", "message": "75%", "color": "yellowgreen"},
        )
        latest = json.loads(files["project-reports/data/latest.json"])
        self.assertEqual([entry["name"] for entry in latest["project-reports"]], ["o/broken", "o/first", "o/second"])

    def test_each_gate_and_next_step_has_the_id_the_report_gives_it(self) -> None:
        """Built from its check, ecosystem and unit (upstream #550), so a night recorded before the ids has them too."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        page = pages["project-reports/projects/o--first.html"]
        self.assertIn('<tr id="check-static-analysis--rust--root"><td><code>static-analysis</code> <a ', page)
        self.assertIn('<tr id="step-fuzz-testing--rust--root"><td>', page)

    def test_latest_json_is_a_versioned_format_with_its_schema(self) -> None:
        """`data/latest.json` has the JSON envelope (upstream #467), with `score_version` apart from `version`."""
        with _directory() as data:
            self._data(data)
            _, files = build(self.LISTED, data, "https://o.github.io/p/")
        latest = json.loads(files["project-reports/data/latest.json"])
        self.assertEqual((latest["format"], latest["version"]), ("project-reports", JSON_FORMATS["project-reports"]))
        rows = {row["name"]: row for row in latest["project-reports"]}
        self.assertEqual((rows["o/first"]["score_version"], rows["o/broken"]["score_version"]), (SCORE_VERSION, None))
        self.assertNotIn("version", rows["o/first"])
        assert_conforms(self, latest, "project-reports")

    def test_a_project_page_leads_with_what_to_do(self) -> None:
        """Where the points are lost and the next steps come before the history (upstream #455)."""
        with _directory() as data:
            self._data(data)
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        page = pages["project-reports/projects/o--first.html"]
        self.assertIn('<a href="https://github.com/o/first">o/first</a>, a Rust project', page)
        order = [page.index(heading) for heading in ("<h2>Next steps</h2>", "The score, night by night", "Every gate")]
        self.assertEqual(order, sorted(order))

    def test_a_project_s_full_report_is_published_and_linked(self) -> None:
        with _directory() as data:
            with _directory() as results:
                write({**_result("o/first", 50), REPORT: "<!DOCTYPE html>report"}, results)
                record(results, data, "2026-11-18")
            pages, files = build(self.LISTED, data, "https://o.github.io/p/")
        self.assertEqual(files["project-reports/reports/o--first.html"], "<!DOCTYPE html>report")
        self.assertIn('<a href="../reports/o--first.html">', pages["project-reports/projects/o--first.html"])

    def test_a_long_list_of_next_steps_is_cut(self) -> None:
        step = _step()
        with _directory() as data:
            with _directory() as results:
                write(_result("o/first", 50, next_steps=[step] * 12), results)
                record(results, data, "2026-11-18")
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        page = pages["project-reports/projects/o--first.html"]
        self.assertIn("what it means ↗</a></td><td>the whole project</td>", page)
        self.assertIn("And 2 more.", page)

    def test_an_unread_item_s_step_names_it_and_where_it_is(self) -> None:
        """An unread item's step (upstream #586) has no check: it is named `not read`, at its file and line."""
        unread = {"text": "not read: the action o/a@v1: its action.yml is not read", "file": "ci.yml", "line": 7}
        step = _step(
            check="", id="step-unread-0123456789ab", unread=unread, message="the action o/a@v1", status="UNKNOWN"
        )
        with _directory() as data:
            with _directory() as results:
                write(_result("o/first", 50, next_steps=[step]), results)
                record(results, data, "2026-11-18")
            pages, _ = build(self.LISTED, data, "https://o.github.io/p/")
        page = pages["project-reports/projects/o--first.html"]
        self.assertIn('<tr id="step-unread-0123456789ab"><td><strong class="plus">+1.0</strong></td>', page)
        self.assertIn("<td>not read</td><td>ci.yml:7</td>", page)

    def test_badges(self) -> None:
        self.assertEqual(badge(_result("o/r", 100))["color"], "brightgreen")
        self.assertEqual(badge(_result("o/r", 99.6))["color"], "yellowgreen")  # every gate in place, or not green
        self.assertEqual(badge(_result("o/r", 49.9))["color"], "orange")
        self.assertEqual(badge(_result("o/r", 12.3))["color"], "red")
        self.assertEqual(badge(_result("o/r", 12.3))["message"], "12%")
        self.assertEqual(badge(failed(EvaluationTests.ENTRY, "x", validator="v"))["message"], "error")

    def test_sparkline(self) -> None:
        self.assertEqual(sparkline([50]), "")
        self.assertIn('points="0.0,20.0 120.0,10.0 240.0,0.0"', sparkline([50, 75, 100]))
        self.assertIn('points="0.0,20.0 240.0,0.0"', sparkline([60, 120]))


class PreviewTests(unittest.TestCase):
    NEW = Entry(name="new/one", language="Rust", consent="https://github.com/new/one/issues/9")

    def _scored(self, entry: Entry) -> dict[str, object]:
        return _result(
            entry.name,
            50,
            next_steps=[_step(ecosystem="Rust", unit=".", tier="core", points=25), _step(check="license", points=12.5)],
        )

    def test_a_new_entry_is_previewed_with_its_score_and_next_steps(self) -> None:
        ok, preview = check([ENTRY], [ENTRY, self.NEW], lambda _: PUBLIC, self._scored)
        self.assertTrue(ok)
        self.assertTrue(preview.startswith(PREVIEW_MARKER + "\n## Project report preview\n"))
        self.assertIn("### [new/one](https://github.com/new/one), a Rust project", preview)
        self.assertNotIn("board", preview)
        self.assertIn("**50% · 3 of 4 gates in place**", preview)
        self.assertIn("- `coverage` (Rust): +25.0 points\n- `license`: +12.5 points\n", preview)
        self.assertNotIn("owner/repo", preview)

    def test_an_unread_item_s_step_is_previewed_with_what_was_not_read(self) -> None:
        def unread(entry: Entry) -> dict[str, object]:
            return _result(entry.name, 50, next_steps=[_step(check="", message="the action o/a@v1", points=30)])

        _, preview = check([], [self.NEW], lambda _: PUBLIC, unread)
        self.assertIn("- not read (the action o/a@v1): +30.0 points\n", preview)

    def test_problems_fail_the_check_and_skip_the_evaluation(self) -> None:
        def never(_: Entry) -> dict[str, object]:
            raise AssertionError("evaluated")

        ok, preview = check([], [self.NEW], lambda _: Repository(found=False), never)
        self.assertFalse(ok)
        self.assertIn("Can not join yet:\n\n- https://github.com/new/one is not a public repository", preview)

    def test_a_duplicate_fails_and_an_unscored_entry_says_why(self) -> None:
        twice = [self.NEW, Entry(name="NEW/one", language="Go", consent=SEED)]
        ok, preview = check([], twice, lambda _: PUBLIC, lambda entry: failed(entry, "fetch failed", validator="v"))
        self.assertFalse(ok)
        self.assertIn("Listed more than once: new/one", preview)
        self.assertIn("Could not be scored: fetch failed", preview)

    def test_an_entry_without_next_steps_and_one_rounded_down(self) -> None:
        def complete(entry: Entry) -> dict[str, object]:
            return _result(entry.name, 99.6)

        _, preview = check([], [self.NEW], lambda _: PUBLIC, complete)
        self.assertIn("**99% · 3 of 4 gates in place**\n\nScored by", preview)

    def test_only_the_seed_list_is_seeded(self) -> None:
        """Entries need maintainer consent (upstream #295, decision 6): new or consented entries cannot be seeds."""
        seeded = Entry(name="new/one", language="Rust", consent=SEED)
        message = 'only the seed list may say `consent = "seed"`: link to the maintainers\' approval'
        for base in ([], [self.NEW]):
            with self.subTest(base=base):
                ok, preview = check(base, [seeded], lambda _: PUBLIC, self._scored)
                self.assertFalse(ok)
                self.assertIn(message, preview)
        ok, _ = check([seeded], [dataclasses.replace(seeded, branch="dev")], lambda _: PUBLIC, self._scored)
        self.assertTrue(ok)

    def test_a_reference_project_joins_without_an_osi_licence(self) -> None:
        """The preview passes `reference` for corpus/reference.toml's names only (#971)."""
        unlicensed = Repository(found=True, license="NOASSERTION")
        for name, ok in (("NatLabRockies/EnergyPlus", True), ("new/one", False)):
            entry = Entry(name=name, language="C++", consent="https://github.com/o/r/issues/1")
            with self.subTest(name=name):
                self.assertEqual(check([], [entry], lambda _: unlicensed, self._scored)[0], ok)

    def test_nothing_changed(self) -> None:
        self.assertIn("No entry is added or changed.", check([ENTRY], [ENTRY], lambda _: PUBLIC, self._scored)[1])


class CommandTests(unittest.TestCase):
    def _run(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def test_matrix_lists_every_name(self) -> None:
        code, output, _ = self._run("matrix")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), [entry.name for entry in entries()])

    def test_the_nightly_matrix_lists_only_the_projects_with_new_commits(self) -> None:
        """Nightly re-scoring is for new commits, projects or score versions only (upstream #295, decision 7)."""
        listed = [
            Entry(name="o/same", language="Go", consent=SEED),
            Entry(name="o/moved", language="Go", consent=SEED),
            Entry(name="o/new", language="Go", consent=SEED),
            Entry(name="o/old-score", language="Go", consent=SEED),
            Entry(name="o/unread", language="Go", consent=SEED),
        ]
        older = _result("o/old-score", 50, commit="a" * 40)
        # A loaded report's score is typed object.
        older["score"] = {**older["score"], "version": "0"}  # type: ignore[dict-item]
        heads = {"o/same": "a" * 40, "o/moved": "b" * 40, "o/new": "c" * 40, "o/old-score": "a" * 40, "o/unread": None}
        with _directory() as data:
            with _directory() as results:
                for name in ("o/same", "o/moved", "o/unread"):
                    write(_result(name, 50, commit="a" * 40), results)
                write(older, results)
                record(results, data, "2026-11-17")
            self.assertEqual(changed_since(listed, data, heads.get), ["o/moved", "o/new", "o/old-score", "o/unread"])
            self.assertEqual(changed_since(listed, data / "absent", heads.get), [entry.name for entry in listed])

    def test_matrix_changed_asks_git_for_each_head(self) -> None:
        with _directory() as root:
            origin = root / "origin"
            origin.mkdir()
            _git(origin, "init", "--quiet", "-b", "main")
            (origin / "README.md").write_text("x\n")
            _git(origin, "add", ".")
            _git(origin, "commit", "--quiet", "-m", "x")
            head = _git(origin, "rev-parse", "HEAD")
            self.assertEqual(remote_head(Entry(name="o/r", language="Go", consent=SEED), url=str(origin)), head)
            missing = Entry(name="o/r", language="Go", consent=SEED, branch="nope")
            self.assertIsNone(remote_head(missing, url=str(origin)))
            code, output, _ = self._run(
                "--manifest", str(self._manifest(root, origin)), "matrix", "--changed", str(root / "data")
            )
        self.assertEqual((code, json.loads(output)), (0, ["o/r"]))

    def test_record_adds_the_results(self) -> None:
        with _directory() as root:
            write(_result("o/r", 50), root / "results")
            code, output, _ = self._run("record", str(root / "results"), str(root / "data"), "--date", "2026-11-18")
            self.assertEqual((code, output), (0, "o/r\n"))
            self.assertTrue((root / "data" / "history" / "o--r.jsonl").is_file())

    def test_a_broken_manifest_is_an_error(self) -> None:
        with _directory() as root:
            (root / "projects.toml").write_text("[[project]]\nname = 1\n")
            code, _, errors = self._run("--manifest", str(root / "projects.toml"), "matrix")
        self.assertEqual(code, 1)
        self.assertIn("project_reports: ", errors)

    def _manifest(self, root: Path, origin: Path) -> Path:
        """A one-entry manifest whose checkout in `root / "cache"` fetches from `origin`."""
        (root / "projects.toml").write_text(
            '[[project]]\nname = "o/r"\nlanguage = "Python"\nkind = "library"\nconsent = "seed"\n'
        )
        (root / "cache" / "o--r").mkdir(parents=True)
        _git(root / "cache" / "o--r", "init", "--quiet")
        _git(root / "cache" / "o--r", "remote", "add", "origin", origin.as_uri())
        return root / "projects.toml"

    def test_evaluate_fetches_and_scores_each_project(self) -> None:
        with _directory() as root:
            origin = root / "origin"
            shutil.copytree(FIXTURES / "well_configured_python", origin)
            _git(origin, "init", "--quiet")
            _git(origin, "add", ".")
            _git(origin, "commit", "--quiet", "-m", "fixture")
            manifest = self._manifest(root, origin)
            code, _, _ = self._run(
                "--manifest", str(manifest), "evaluate", str(root / "out"), "o/r", "--cache", str(root / "cache")
            )
            result = json.loads((root / "out" / "o--r.json").read_text())
            self.assertEqual(result["commit"], _git(origin, "rev-parse", "HEAD"))
        self.assertEqual(code, 0)
        self.assertGreater(result["score"]["percent"], 0)

    def test_check_writes_the_preview_and_fails_on_a_problem(self) -> None:
        with _directory() as root:
            (root / "projects.toml").write_text(
                '[[project]]\nname = "o/r"\nlanguage = "Python"\nkind = "library"\nconsent = "no"\n'
            )
            with mock.patch("project_reports.__main__.github_repository", return_value=PUBLIC) as asked:
                code, output, _ = self._run(
                    *("--manifest", str(root / "projects.toml"), "check"),
                    *("--base", str(root / "missing.toml"), "--out", str(root / "out" / "preview.md")),
                )
            preview = (root / "out" / "preview.md").read_text()
        self.assertEqual(code, 1)
        self.assertEqual(output, preview + "\n")
        self.assertIn("`consent` must link", preview)
        asked.assert_called_once_with("o/r", mock.ANY)

    def test_check_reads_a_base_from_before_kinds(self) -> None:
        """An older base manifest lacking a field (`kind`) is still read, so old entries are told from new ones."""
        with _directory() as root:
            entry = '[[project]]\nname = "o/r"\nlanguage = "Python"\nconsent = "seed"\n'
            (root / "base.toml").write_text(entry)
            (root / "projects.toml").write_text(entry.replace("consent", 'kind = "library"\nconsent'))
            with mock.patch("project_reports.__main__.github_repository", return_value=PUBLIC):
                code, output, _ = self._run(
                    *("--manifest", str(root / "projects.toml"), "check"),
                    *("--base", str(root / "base.toml"), "--out", str(root / "out" / "preview.md")),
                )
        self.assertEqual(code, 0, output)
        self.assertIn("No entry is added or changed.", output)

    def test_evaluate_writes_an_unscored_result_for_a_project_that_can_not_be_fetched(self) -> None:
        with _directory() as root:
            (root / "projects.toml").write_text(
                '[[project]]\nname = "o/r"\nlanguage = "Go"\nkind = "library"\nconsent = "seed"\n'
            )
            (root / "cache" / "o--r").mkdir(parents=True)
            _git(root / "cache" / "o--r", "init", "--quiet")
            _git(root / "cache" / "o--r", "remote", "add", "origin", (root / "missing").as_uri())
            code, output, _ = self._run(
                "--manifest", str(root / "projects.toml"), "evaluate", str(root / "out"), "--cache", str(root / "cache")
            )
            self.assertEqual((code, output.strip()), (0, str(root / "out" / "o--r.json")))
            self.assertIn("git fetch failed", json.loads((root / "out" / "o--r.json").read_text())["error"])


def _workflow(name: str) -> Any:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _triggers(name: str) -> set[str]:
    workflow = _workflow(name)
    return set(workflow.get("on", workflow.get(True)))  # PyYAML reads the key `on` as True


class WorkflowTests(unittest.TestCase):
    def test_only_recording_writes_and_only_publishing_deploys(self) -> None:
        workflow = _workflow("project-reports.yml")
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            {name: job.get("permissions") for name, job in workflow["jobs"].items()},
            {
                "list": None,
                "evaluate": None,
                "record": {"contents": "write"},
                "publish": {"contents": "read", "pages": "write", "id-token": "write"},
            },
        )
        self.assertEqual(workflow["jobs"]["publish"]["uses"], "./.github/workflows/pages.yml")

    def test_it_runs_nightly_and_on_demand(self) -> None:
        self.assertEqual(_triggers("project-reports.yml"), {"schedule", "workflow_dispatch"})

    def test_nights_score_what_changed_and_the_week_scores_everything(self) -> None:
        workflow = _workflow("project-reports.yml")
        crons = [entry["cron"] for entry in workflow.get("on", workflow.get(True))["schedule"]]
        self.assertEqual(crons, ["17 3 * * 1-6", "17 3 * * 0"])
        text = (WORKFLOWS / "project-reports.yml").read_text(encoding="utf-8")
        self.assertIn("python -m project_reports matrix --changed", text)
        self.assertIn("github.event.schedule == '17 3 * * 0'", text)
        jobs = workflow["jobs"]
        for name in ("evaluate", "record"):
            self.assertIn("needs.list.outputs.projects != '[]'", jobs[name].get("if", ""))

    def test_no_checkout_keeps_its_credentials(self) -> None:
        for name in ("project-reports.yml", "project-reports-check.yml", "pages.yml"):
            for job_name, job in _workflow(name)["jobs"].items():
                for step in job.get("steps", []):
                    if str(step.get("uses", "")).startswith("actions/checkout@"):
                        with self.subTest(workflow=name, job=job_name):
                            self.assertIs(step["with"]["persist-credentials"], False)

    def test_the_check_runs_the_pull_request_s_code_read_only_and_never_comments(self) -> None:
        self.assertEqual(_workflow("project-reports-check.yml")["permissions"], {"contents": "read"})
        self.assertEqual(_triggers("project-reports-check.yml"), {"pull_request"})
        (job,) = _workflow("project-reports-check.yml")["jobs"].values()
        self.assertNotIn("permissions", job)
        script = "\n".join(str(step.get("run", "")) for step in job["steps"])
        self.assertNotRegex(script, r"\bgh (api|pr)\b")

    def test_the_comment_never_checks_out_or_runs_the_pull_request(self) -> None:
        workflow = _workflow("project-reports-comment.yml")
        self.assertEqual(workflow["permissions"], {})
        (job,) = workflow["jobs"].values()
        self.assertEqual(job["permissions"], {"actions": "read", "pull-requests": "write"})
        self.assertFalse([step for step in job["steps"] if "checkout" in str(step.get("uses", ""))])
        script = "\n".join(str(step.get("run", "")) for step in job["steps"])
        self.assertIn("tr -cd '0-9'", script)
        self.assertIn('if [ "$head" != "$HEAD_SHA" ]', script)
        self.assertNotIn("GITHUB_ENV", script)
        self.assertIn(PREVIEW_MARKER, script)

    def test_the_site_is_built_with_the_reports_data(self) -> None:
        self.assertIn("workflow_call", _triggers("pages.yml"))
        self.assertIn("--project-reports", (WORKFLOWS / "pages.yml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
