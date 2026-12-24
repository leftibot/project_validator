"""The repository file, `.project_validator.toml` (docs/rules.md, section 3): exact paths with reasons, listed in the
report and the score; `--compare` refuses runs that judged different code."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from project_validator.comparison import ComparisonError, compare
from project_validator.core import Status
from project_validator.losses import NAMED_TITLE, named_entries
from project_validator.named import COMMAND_LINE, FILE_NAME, Named, read_named
from project_validator.score import score
from tests.support import json_output, temp_project
from tests.test_cli import run_cli
from tests.test_score import place, report

CODE = {
    "src/main.c": "int main(void) { return 0; }\n",
    "tools/gen.py": "print(1)\n",
    "bad/a.py": "x =\n",
    "lib/dav.js": "var x\n",
}
NAMED = (
    '[auxiliary]\n"tools/" = "a generator run by hand"\n[test-data]\n"bad/a.py" = "deliberately broken"\n'
    '[vendored]\n"lib/dav.js" = "copy of tsdav 2.0.3"\n'
)

# The scope the score records for NAMED, table by table.
SCOPE = {
    "auxiliary": {"tools": "a generator run by hand"},
    "test-data": {"bad/a.py": "deliberately broken"},
    "vendored": {"lib/dav.js": "copy of tsdav 2.0.3"},
}


class ReadingTests(unittest.TestCase):
    def test_entries_are_exact_paths_with_reasons(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            self.assertEqual(
                read_named(root),
                Named(
                    auxiliary={"tools": "a generator run by hand"},
                    test_data={"bad/a.py": "deliberately broken"},
                    vendored={"lib/dav.js": "copy of tsdav 2.0.3"},
                ),
            )

    def test_no_file_names_nothing(self) -> None:
        with temp_project(CODE) as root:
            self.assertEqual(read_named(root), Named())

    def test_refused_entries(self) -> None:
        refused = {
            '[auxiliary]\n"tools/*" = "x"\n': "no wildcards",
            '[auxiliary]\n"doc/**/bad.py" = "x"\n': "no wildcards",
            '[auxiliary]\n"/tools" = "x"\n': "relative to the project root",
            '[auxiliary]\n"../tools" = "x"\n': "relative to the project root",
            '[auxiliary]\n"gone" = "x"\n': "no such file or directory",
            '[auxiliary]\n"tools" = ""\n': "the reason",
            '[auxiliary]\n"tools" = 1\n': "the reason",
            '[vendor]\n"tools" = "x"\n': "unknown table vendor; only auxiliary, test-data, vendored",
            "[vendor]\n[tests]\n": "unknown table tests, vendor;",
            '[test-data]\n"tools" = "x"\n"bad" = "x"\n[vendored]\n"tools" = "y"\n"bad" = "y"\n': (
                "^.project_validator.toml: bad, tools named both test data and vendored$"
            ),
            '[auxiliary]\n"tools" = "x"\n[test-data]\n"tools" = "y"\n': "both auxiliary and test data",
            "auxiliary = 1\n": r"\[auxiliary\] must be a table",
            "vendored = 1\n": r"\[vendored\] must be a table",
            "[auxiliary\n": FILE_NAME,
        }
        for text, said in refused.items():
            with (
                self.subTest(text=text),
                temp_project({**CODE, FILE_NAME: text}) as root,
                self.assertRaisesRegex(ValueError, said),
            ):
                read_named(root)

    def test_a_refused_file_is_a_usage_error(self) -> None:
        with temp_project({**CODE, FILE_NAME: '[auxiliary]\n"tools/*" = "x"\n'}) as root:
            code, _, error = run_cli(str(root))
        self.assertEqual(code, 2)
        self.assertIn("no wildcards", error)


class JudgingTests(unittest.TestCase):
    def test_named_code_is_auxiliary_and_test_data_is_not_judged(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--score", "--allow-unknown")
            _, facts, _ = run_cli(str(root), "--facts")
        found = json.loads(output)
        auxiliary = {
            (found_place["ecosystem"], tuple(found_place["auxiliary"]))
            for result in found["results"]
            for found_place in result["places"]
            if found_place["auxiliary"]
        }
        self.assertEqual(auxiliary, {("Python", ("tools",))})
        sources = {fact["origin"]: fact["role"] for fact in json_output(facts, "facts") if fact["kind"] == "SourceFile"}
        self.assertNotIn("bad/a.py", sources)
        self.assertEqual((sources["lib/dav.js"], sources["tools/gen.py"]), ("vendored", "tooling"))
        self.assertNotIn(
            "JavaScript", {place["ecosystem"] for result in found["results"] for place in result["places"]}
        )
        self.assertEqual(found["score"]["scope"], SCOPE)

    def test_each_named_entry_is_shown(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--allow-unknown")
        details = [detail for detail in json.loads(output)["about"] if detail["group"] == "Named code"]
        entries = [(path, reason) for named in SCOPE.values() for path, reason in named.items()]
        self.assertEqual([detail["subject"] for detail in details], ["auxiliary", "test data", "vendored"])
        self.assertEqual(
            [(detail["text"], detail["data"]) for detail in details],
            [(f"{path}: {reason} ({FILE_NAME})", {"path": path, "reason": reason}) for path, reason in entries],
        )

    def test_vendored_code_counts_as_committed_third_party_code(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--only", "dependency-management", "--allow-unknown")
        [dependencies] = json.loads(output)["results"]
        self.assertIn(f"third-party code is committed (lib/dav.js ({FILE_NAME}))", dependencies["message"])

    def test_vendored_code_shows_its_licence_as_a_vendored_directory_does(self) -> None:
        zlib = (
            "This software is provided 'as-is', without any express or implied\nwarranty.  In no event will the "
            "authors be held liable for any damages\narising from the use of this software.\n\nPermission is "
            "granted to anyone to use this software for any purpose,\nincluding commercial applications, and to "
            "alter it and redistribute it\nfreely, subject to the following restrictions:\n"
        )
        files = {
            "src/main.c": "int main(void) { return 0; }\n",
            "ext/zlib/LICENSE": zlib,
            "ext/zlib/zlib.c": "int z;\n",
        }
        with temp_project({**files, FILE_NAME: '[vendored]\n"ext/zlib" = "zlib 1.3.1"\n'}) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--allow-unknown")
        licences = [detail["text"] for detail in json.loads(output)["about"] if detail["group"] == "Licences"]
        self.assertIn("ext/zlib/LICENSE holds Zlib", licences)

    def test_command_line_lists_are_marked_and_recorded(self) -> None:
        with temp_project(CODE) as root:
            given = ("--auxiliary", "tools/", "--auxiliary", "bad/")
            _, output, _ = run_cli(str(root), "--format", "json", "--score", "--allow-unknown", *given)
        found = json.loads(output)
        listed = [detail for detail in found["about"] if detail["group"] == "Named code"]
        self.assertEqual(
            [(detail["subject"], detail["text"], detail["data"]) for detail in listed],
            [("--auxiliary", f"--auxiliary tools/ bad/: {COMMAND_LINE}", {"names": ["tools/", "bad/"]})],
        )
        self.assertEqual(found["score"]["scope"], {"command line": {"--auxiliary": ["tools/", "bad/"]}})

    def test_nothing_named_shows_and_records_nothing(self) -> None:
        with temp_project(CODE) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--score", "--allow-unknown")
        found = json.loads(output)
        self.assertNotIn("scope", found["score"])
        self.assertFalse([detail for detail in found["about"] if detail["group"] == "Named code"])


class LedgerTests(unittest.TestCase):
    def test_the_ledger_lists_every_entry(self) -> None:
        scope = {
            "auxiliary": {"tools": "a generator run by hand"},
            "test-data": {"bad/a.py": "deliberately broken"},
            "vendored": {"lib/dav.js": "copy of tsdav 2.0.3"},
            "command line": {"--auxiliary": ["docs/"]},
        }
        self.assertEqual(
            named_entries(scope),
            [
                "auxiliary: tools (a generator run by hand)",
                "test data, not judged: bad/a.py (deliberately broken)",
                "vendored, not judged: lib/dav.js (copy of tsdav 2.0.3)",
                f"--auxiliary docs/: {COMMAND_LINE}",
            ],
        )

    def test_each_report_shows_the_entries(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            _, text, _ = run_cli(str(root), "--score", "--allow-unknown", "--format", "text")
            _, html, _ = run_cli(str(root), "--score", "--allow-unknown", "--format", "html")
        for output in (text, html):
            with self.subTest(output=output[:20]):
                self.assertIn(NAMED_TITLE, output)
                self.assertIn("test data, not judged: bad/a.py (deliberately broken)", output)


class CompareTests(unittest.TestCase):
    REPORTS = (report("static-analysis", Status.PASS, place(Status.PASS, "clang-tidy")),)

    def _scored(self, scope: dict[str, object]) -> dict[str, object]:
        data: dict[str, object] = json.loads(json.dumps(replace(score(self.REPORTS), scope=scope).as_dict()))
        return data

    def test_runs_whose_lists_differ_are_not_compared(self) -> None:
        differing: tuple[tuple[dict[str, object], dict[str, object]], ...] = (
            ({}, {"auxiliary": {"tools": "x"}}),
            ({"test-data": {"a": "x"}}, {"test-data": {"b": "x"}}),
            ({"command line": {"--auxiliary": ["tools/"]}}, {"command line": {"--auxiliary": ["docs/"]}}),
        )
        for before, after in differing:
            with self.subTest(before=before, after=after), self.assertRaisesRegex(ComparisonError, "different code"):
                compare(self._scored(before), replace(score(self.REPORTS), scope=after))

    def test_a_changed_reason_is_still_compared(self) -> None:
        before = self._scored({"auxiliary": {"tools": "x"}})
        compared = compare(before, replace(score(self.REPORTS), scope={"auxiliary": {"tools": "y"}}))
        self.assertEqual(compared.regressions, ())


if __name__ == "__main__":
    unittest.main()
