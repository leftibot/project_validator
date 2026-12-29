"""The repository file, `.emptyproof.toml` (docs/rules.md, section 3): exact paths with reasons, listed in the
report and the score; `--compare` refuses runs that judged different code."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace

from emptyproof.comparison import ComparisonError, compare
from emptyproof.core import Status
from emptyproof.facts import Facts
from emptyproof.facts.analysis import ANALYSIS, CHECKS
from emptyproof.facts.formatting import FORMAT, Enforcement
from emptyproof.facts.practices import PracticeName
from emptyproof.losses import NAMED_TITLE, named_entries
from emptyproof.named import COMMAND_LINE, FILE_NAME, Named, read_named
from emptyproof.questions.formatting import FormatAnswer, format_answer
from emptyproof.questions.practices import practice_answers
from emptyproof.questions.tooling import aspect_answers, extended
from emptyproof.score import score
from tests.support import checks_named, github_job, json_output, make_context, temp_project
from tests.test_cli import run_cli
from tests.test_score import place, report

# The product outweighs the named code: at a third of the code lines it would be product (docs/rules.md section 3).
CODE = {
    "src/main.c": "".join(f"int f{n}(void) {{ return {n}; }}\n" for n in range(6)),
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


# A product unit with its tests beside it (#714).
_TESTS_BESIDE = {
    "pyproject.toml": "[project]\nname = 'a'\n",
    "src/a/__init__.py": "x = 1\n" * 10,
    "tests/test_a.py": "def test_a():\n    assert 1\n",
    **github_job("lint", "ruff check src && ruff format --check . && pytest"),
}
_TESTS_ONLY = ("only in test code",)


def _facts_of_tests_beside() -> Facts:
    with temp_project(_TESTS_BESIDE) as root:
        return make_context(root).facts


class AnswersApartTests(unittest.TestCase):
    """Each question gives tests beside the product an answer apart, built when it is asked (#714)."""

    def test_a_tool_question_answers_the_tests_apart(self) -> None:
        found = aspect_answers(ANALYSIS, CHECKS)("Python", _facts_of_tests_beside())
        self.assertEqual([(answer.unit, named) for answer, named in found.apart], [(".", _TESTS_ONLY)])

    def test_an_extended_question_extends_the_answers_apart_too(self) -> None:
        found = extended(aspect_answers(FORMAT, Enforcement.CHECK), format_answer)("Python", _facts_of_tests_beside())
        self.assertEqual(
            [(type(answer), answer.unit, named) for answer, named in found.apart], [(FormatAnswer, ".", _TESTS_ONLY)]
        )

    def test_a_unit_s_tests_weigh_their_share_of_its_lines(self) -> None:
        """9 product lines and 3 of tests in the root: the tests' place weighs a quarter of the unit; another unit's
        code is not counted (#934, #714)."""
        files = {
            **_TESTS_BESIDE,
            "src/a/__init__.py": "x = 1\n" * 9,
            "tests/test_a.py": "def test_a():\n    assert 1\ny = 2\n",
            "lib/pyproject.toml": "[project]\nname = 'b'\n",
            "lib/b/__init__.py": "z = 1\n" * 30,
        }
        with temp_project(files) as root:
            places = checks_named("static-analysis")[0].run(make_context(root)).places
        self.assertEqual(
            [(found.unit, found.auxiliary, found.part) for found in places],
            [(".", (), 0.75), (".", _TESTS_ONLY, 0.25), ("lib", (), 1.0)],
        )

    def test_a_practice_answers_the_tests_as_their_unit(self) -> None:
        found = practice_answers(PracticeName.WARNINGS)("Python", _facts_of_tests_beside())
        self.assertEqual(found.apart, ((found.units[0], _TESTS_ONLY),))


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

    def test_the_file_s_old_name_is_refused_with_its_new_one(self) -> None:
        """#956: a clean break, so `.project_validator.toml` is not read, and not ignored unseen either."""
        for files in ({".project_validator.toml": NAMED}, {".project_validator.toml": NAMED, FILE_NAME: NAMED}):
            with (
                self.subTest(files=list(files)),
                temp_project({**CODE, **files}) as root,
                self.assertRaisesRegex(
                    ValueError, r"^\.project_validator\.toml: emptyproof reads \.emptyproof\.toml now; rename the file$"
                ),
            ):
                read_named(root)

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
                "^.emptyproof.toml: bad, tools named both test data and vendored$"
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

    def test_tests_beside_product_code_are_judged_apart(self) -> None:
        """Test files in a product unit are asked the auxiliary checks in a place of their own (docs/rules.md
        section 3, #714)."""
        files = {
            "pyproject.toml": "[project]\nname = 'a'\n",
            "src/a/__init__.py": "x = 1\n" * 10,
            "tests/test_a.py": "def test_a():\n    assert 1\n",
            **github_job("lint", "ruff check src && pytest"),
        }
        with temp_project(files) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--allow-unknown")
        found = {result["check"]: result for result in json.loads(output)["results"]}
        said = [(place["auxiliary"], place["status"]) for place in found["static-analysis"]["places"]]
        self.assertEqual(said, [([], "PASS"), (["only in test code"], "FAIL")])
        self.assertEqual(len(found["data-wellformed"]["places"]), len(found["data-wellformed"]["places"][:1]))

    def test_named_code_beside_product_code_of_its_language_is_judged_apart(self) -> None:
        """Product reach leaves out named code; the named code is a place of its own, auxiliary (#714)."""
        files = {
            "src/app.py": "print(2)\n" * 3,
            "tools/gen.py": "print(1)\n",
            FILE_NAME: '[auxiliary]\n"tools/" = "a generator run by hand"\n',
            **github_job("lint", "ruff check src"),
        }
        with temp_project(files) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--allow-unknown")
        analysis = next(result for result in json.loads(output)["results"] if result["check"] == "static-analysis")
        python = [
            (place["auxiliary"], place["status"]) for place in analysis["places"] if place["ecosystem"] == "Python"
        ]
        self.assertEqual(python, [([], "PASS"), (["tools"], "FAIL")])

    def test_each_named_entry_is_shown(self) -> None:
        with temp_project({**CODE, FILE_NAME: NAMED}) as root:
            _, output, _ = run_cli(str(root), "--format", "json", "--allow-unknown")
        details = [detail for detail in json.loads(output)["about"] if detail["group"] == "Named code"]
        entries = [(path, reason) for named in SCOPE.values() for path, reason in named.items()]
        self.assertEqual([detail["subject"] for detail in details], ["auxiliary", "test data", "vendored"])
        self.assertEqual(
            [(detail["text"], detail["data"]) for detail in details],
            [(f"{path} ({reason}): {FILE_NAME}", {"path": path, "reason": reason}) for path, reason in entries],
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
