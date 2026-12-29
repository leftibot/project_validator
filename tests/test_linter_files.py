"""The files each linter of a multi-linter runner reads (upstream #565): a run counts only for the languages of the
files it is given (MegaLinter's descriptor, super-linter's file types, a pre-commit hook's `files:`), narrowed by the
runner's filters; a filter that leaves nothing checks nothing."""

from __future__ import annotations

import json
import tomllib
import unittest
from pathlib import Path

import emptyproof
from emptyproof.checks.code_formatting import code_formatting
from emptyproof.core import Status
from emptyproof.ecosystems.model import OBJECTIVE_C
from emptyproof.facts import Facts, Unknown
from emptyproof.facts.tools import InertRun, ToolRun
from emptyproof.tools import megalinter, super_linter
from tests.support import GITHUB_WORKFLOW, github_action_env, make_context, project_facts, temp_project

# A C and C++ project with a clang-format configuration.
C_AND_CPP = {
    ".clang-format": "BasedOnStyle: LLVM\n",
    "src/a.c": "int f(void) { return 0; }\n",
    "src/b.cpp": "int main() {}\n",
    "CMakeLists.txt": "project(x C CXX)\nadd_executable(x src/a.c src/b.cpp)\n",
}
_C_CPP = "oxsecurity/megalinter/flavors/c_cpp@v10"
_SUPER_LINTER = "super-linter/super-linter@v7"


def _languages(facts: Facts, tool: str) -> tuple[set[str], set[str]]:
    """The languages `tool` runs for, and those it runs for but checks nothing of; languages the project has no files
    of (Objective-C) are left out, as no file selection can leave them out."""
    ran = {language for run in facts.of(ToolRun) if run.tool == tool for language in run.languages}
    inert = {language for run in facts.of(InertRun) if run.tool == tool for language in run.languages}
    return ran - OBJECTIVE_C, inert - OBJECTIVE_C


class LinterFilesTests(unittest.TestCase):
    def test_a_cpp_linter_of_megalinter_checks_no_c(self) -> None:
        """MegaLinter runs `CPP_CLANG_FORMAT` over its descriptor's files: in a C and C++ project, the C++ ones
        alone. `C_CLANG_FORMAT` runs it over the C ones."""
        cpp = {".mega-linter.yml": "ENABLE_LINTERS: [CPP_CLANG_FORMAT]\n", **github_action_env(_C_CPP)}
        self.assertEqual(_languages(project_facts({**C_AND_CPP, **cpp}), "clang-format"), ({"C++"}, {"C"}))
        with temp_project({**C_AND_CPP, **cpp}) as root:
            result = code_formatting.run(make_context(root))
        statuses = {place.ecosystem: place.result.status for place in result.places}
        self.assertNotEqual(statuses["C"], Status.PASS, result)
        self.assertEqual(statuses["C++"], Status.PASS, result)
        self.assertIn("C: clang-format runs in CI but checks nothing (its settings leave it no file of C", str(result))
        both = {".mega-linter.yml": "ENABLE: [C, CPP]\n", **github_action_env(_C_CPP)}
        self.assertEqual(_languages(project_facts({**C_AND_CPP, **both}), "clang-format")[0], {"C", "C++"})

    def test_a_filter_that_leaves_a_linter_nothing_makes_it_check_nothing(self) -> None:
        for name, files in (
            (
                "super-linter",
                github_action_env(_SUPER_LINTER, {"VALIDATE_CLANG_FORMAT": "true", "FILTER_REGEX_EXCLUDE": ".*"}),
            ),
            (
                "MegaLinter",
                {".mega-linter.yml": "ENABLE: [C, CPP]\nFILTER_REGEX_INCLUDE: (lib/)\n", **github_action_env(_C_CPP)},
            ),
            (
                "the linter's own",
                {
                    ".mega-linter.yml": "ENABLE: [CPP]\nCPP_CLANG_FORMAT_FILTER_REGEX_EXCLUDE: src/\n",
                    **github_action_env(_C_CPP),
                },
            ),
        ):
            with self.subTest(filter=name):
                ran, inert = _languages(project_facts({**C_AND_CPP, **files}), "clang-format")
                self.assertEqual(ran, set())
                self.assertIn("C++", inert)

    def test_a_filter_that_leaves_some_files_keeps_their_languages(self) -> None:
        files = {**C_AND_CPP, "lib/c.c": "int g(void) { return 1; }\n"}
        env = {"VALIDATE_CLANG_FORMAT": "true", "FILTER_REGEX_INCLUDE": "lib/"}
        self.assertEqual(
            _languages(project_facts({**files, **github_action_env(_SUPER_LINTER, env)}), "clang-format"),
            ({"C"}, {"C++"}),
        )

    def test_a_filter_that_is_no_regular_expression_is_unknown(self) -> None:
        for files in (
            github_action_env(_SUPER_LINTER, {"FILTER_REGEX_EXCLUDE": "(src/"}),
            {".mega-linter.yml": "FILTER_REGEX_INCLUDE: (src/\n", **github_action_env(_C_CPP)},
        ):
            with self.subTest(files=files):
                facts = project_facts({**C_AND_CPP, **files})
                self.assertEqual([run.tool for run in facts.of(ToolRun) if run.tool == "clang-format"], [])
                self.assertTrue(any("is no regular expression" in found.reason for found in facts.of(Unknown)))

    def test_super_linter_runs_eslint_for_typescript_alone_when_only_typescript_is_switched_on(self) -> None:
        files = {
            "package.json": '{"name": "a", "devDependencies": {"eslint": "9"}}\n',
            "eslint.config.js": "export default [];\n",
            "src/a.js": "export const a = 1;\n",
            "src/b.ts": "export const b: number = 1;\n",
            "tsconfig.json": "{}\n",
        }
        facts = project_facts({**files, **github_action_env(_SUPER_LINTER, {"VALIDATE_TYPESCRIPT_ES": "true"})})
        ran, inert = _languages(facts, "eslint")
        self.assertIn("TypeScript", ran)
        self.assertNotIn("JavaScript", ran)
        self.assertIn("JavaScript", inert)

    def test_a_pre_commit_hook_s_files_select_its_languages(self) -> None:
        hooks = (
            "repos:\n- repo: https://github.com/pre-commit/mirrors-clang-format\n  rev: v18.1.0\n  hooks:\n"
            "  - id: clang-format\n    files: \\.cpp$\n"
        )
        job = {"runs-on": "ubuntu-latest", "steps": [{"uses": "actions/checkout@v5"}, {"run": "pre-commit run -a"}]}
        files = {**C_AND_CPP, ".pre-commit-config.yaml": hooks, GITHUB_WORKFLOW: json.dumps({"jobs": {"lint": job}})}
        self.assertEqual(_languages(project_facts(files), "clang-format"), ({"C++"}, {"C"}))

    def test_the_table_lists_only_linters_the_runners_have(self) -> None:
        path = Path(emptyproof.__file__).parent / "policy" / "linter_files.toml"
        table = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertLessEqual(set(table["megalinter"]), set(megalinter.LINTERS))
        self.assertLessEqual(set(table["super_linter"]), set(super_linter.LINTERS))
        for runner in ("megalinter", "super_linter"):
            for name, entry in table[runner].items():
                with self.subTest(linter=name):
                    self.assertTrue(entry.get("extensions") or entry.get("names"))
                    self.assertTrue(all(str(found).startswith(".") for found in entry.get("extensions", ())))
