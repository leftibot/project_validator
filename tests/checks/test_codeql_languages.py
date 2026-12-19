"""CodeQL scans the languages its `init` step names, not every language it can read (upstream #733)."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import ClassVar

from project_validator.checks.security_scanning import security_scanning
from project_validator.core import Options, Result, Status
from project_validator.facts import Command, Facts
from project_validator.facts.security import SCANS, SECURITY, scanned, scanner
from project_validator.facts.tools import InertRun, Only, Run, ToolRun, tool_runs
from project_validator.questions.tooling import aspect_answers
from project_validator.tools.scanners import multi_language_scanners
from tests.support import GITHUB_WORKFLOW, github_job, make_context, run_check, temp_project

PYTHON = {"pyproject.toml": '[project]\nname = "app"\nversion = "1"\n', "app/__init__.py": "VALUE = 1\n"}
CPP = {"CMakeLists.txt": "project(app CXX)\nadd_executable(app src/main.cpp)\n", "src/main.cpp": "int main() {}\n"}
ANALYZE: dict[str, object] = {"uses": "github/codeql-action/analyze@v4"}
SCANNED = (
    "CodeQL runs, but fails only GitHub's code-scanning check, on new alerts above the threshold the repository's "
)
NOT_SCANNED = "no code security scanning found in what CI runs"
NAMED = "CodeQL runs in CI but checks nothing (its init step names only `languages: {}`)"


def _init(languages: object = None) -> dict[str, object]:
    step: dict[str, object] = {"uses": "github/codeql-action/init@v4"}
    return step if languages is None else {**step, "with": {"languages": languages}}


def _jobs(**steps: list[dict[str, object]]) -> dict[str, str]:
    """A workflow of jobs, each running its `steps`."""
    jobs = {name: {"runs-on": "ubuntu-latest", "steps": found} for name, found in steps.items()}
    return {GITHUB_WORKFLOW: json.dumps({"on": ["pull_request"], "jobs": jobs})}


def _scanned(*steps: dict[str, object], matrix: dict[str, object] | None = None) -> dict[str, str]:
    job: dict[str, object] = {"runs-on": "ubuntu-latest", "steps": [*steps, ANALYZE]}
    if matrix is not None:
        job["strategy"] = {"matrix": matrix}
    return {GITHUB_WORKFLOW: json.dumps({"on": ["pull_request"], "jobs": {"scan": job}})}


class NamedLanguagesTests(unittest.TestCase):
    def _python(self, *steps: dict[str, object], matrix: dict[str, object] | None = None) -> Result:
        return run_check(security_scanning, {**PYTHON, **_scanned(*steps, matrix=matrix)})

    def test_codeql_scans_a_language_its_init_step_names(self) -> None:
        for languages in ("python", "cpp, python", " Python ,actions", "go,python,", "cobol, python"):
            with self.subTest(languages=languages):
                result = self._python(_init(languages))
                self.assertEqual((result.status, result.message[: len(SCANNED)]), (Status.WARN, SCANNED))

    def test_it_scans_none_it_does_not_name(self) -> None:
        for languages, named in (("cpp, actions", "cpp, actions"), ("actions", "actions"), (" CPP ,go", "CPP, go")):
            with self.subTest(languages=languages):
                result = self._python(_init(languages))
                self.assertEqual((result.status, result.message), (Status.FAIL, NOT_SCANNED))
                self.assertIn(NAMED.format(named), result.details)

    def test_with_no_languages_named_it_detects_them(self) -> None:
        for steps in ((), (_init(),), (_init(""),), (_init(" , "),)):
            with self.subTest(steps=steps):
                self.assertEqual(self._python(*steps).status, Status.WARN)

    def test_each_of_its_names_for_a_language_counts(self) -> None:
        for name in ("cpp", "c-cpp", "c", "c++", "c-c++"):
            with self.subTest(name=name):
                result = run_check(security_scanning, {**CPP, **_scanned(_init(name))})
                self.assertEqual(result.status, Status.WARN)

    def test_a_language_from_the_job_s_matrix_counts(self) -> None:
        matrix: dict[str, object] = {"language": ["cpp", "python"]}
        self.assertEqual(self._python(_init("${{ matrix.language }}"), matrix=matrix).status, Status.WARN)
        result = self._python(_init("${{ matrix.language }}"), matrix={"language": ["cpp", "go"]})
        self.assertEqual((result.status, result.message), (Status.FAIL, NOT_SCANNED))

    def test_each_language_of_a_project_is_judged_by_what_is_named(self) -> None:
        # seasocks: C++ is named, the scripts' Python is not.
        result = run_check(security_scanning, {**CPP, **PYTHON, **_scanned(_init("cpp, actions"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn(f"C++: {SCANNED}", result.message)
        self.assertIn(f"Python: {NOT_SCANNED}", result.message)
        self.assertNotIn("C++: " + NAMED.format("cpp, actions"), result.details)


class UnresolvedLanguagesTests(unittest.TestCase):
    """A `languages` value the files do not settle leaves it unknown which languages are scanned."""

    FILES: ClassVar[dict[str, str]] = {**PYTHON, **_scanned(_init("${{ vars.CODEQL_LANGUAGES }}"))}

    def test_it_is_an_error(self) -> None:
        result = run_check(security_scanning, self.FILES)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("${{ vars.CODEQL_LANGUAGES }}", " ".join((result.message, *result.details)))

    def test_allowed_it_counts_for_nothing(self) -> None:
        with temp_project(self.FILES) as root:
            result = security_scanning.run(make_context(root, options=Options(allow_unknown=True)))
        self.assertEqual((result.status, result.message), (Status.FAIL, NOT_SCANNED))

    def test_a_language_named_beside_it_still_counts(self) -> None:
        files = {**PYTHON, **_scanned(_init("python, ${{ vars.MORE }}"))}
        self.assertEqual(run_check(security_scanning, files).status, Status.WARN)
        # Only the languages not named are unknown.
        result = run_check(security_scanning, {**files, **CPP})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn(f"Python: {SCANNED}", result.message)
        self.assertIn("`languages: python, ${{ vars.MORE }}`", " ".join(result.details))


def _names_python(command: Command, _facts: Facts) -> Run | None:
    """A `scan` command is a run that says it analyses only Python."""
    return replace(scanned(), only=Only(frozenset({"Python"}), "it names only python")) if command.argv else None


class OnlyTests(unittest.TestCase):
    """A run that names its languages is of those alone, whatever its tool reads (`Run.only`)."""

    def test_a_run_naming_some_of_its_tool_s_languages_is_of_those(self) -> None:
        tool = scanner(name="scan", languages=frozenset({"C++", "Python"}), how="", scans=_names_python)
        with temp_project({**CPP, **PYTHON, **github_job("ubuntu-latest", "scan")}) as root:
            found = list(tool_runs(make_context(root).facts, [tool]))
        ran = [sorted(run.languages) for run in found if isinstance(run, ToolRun)]
        inert = [(sorted(run.languages), run.reason) for run in found if isinstance(run, InertRun)]
        self.assertEqual((ran, inert), ([["Python"]], [(["C++"], "it names only python")]))


class FactsTests(unittest.TestCase):
    """What the facts hold of a CodeQL run that names its languages: each ecosystem's CodeQL runs or is inert."""

    C_FAMILY = ("C", "C++")

    def _runs(self, languages: str) -> tuple[list[tuple[str, ...]], list[tuple[str, ...]]]:
        with temp_project({**CPP, **PYTHON, **_scanned(_init(languages))}) as root:
            facts = make_context(root).facts
        ran = sorted(tuple(sorted(run.languages)) for run in facts.where(ToolRun, tool="CodeQL"))
        return ran, sorted(tuple(sorted(run.languages)) for run in facts.where(InertRun, tool="CodeQL"))

    def test_a_run_is_of_the_languages_named_and_inert_for_the_others(self) -> None:
        self.assertEqual(self._runs("python"), ([("Python",)], [self.C_FAMILY]))

    def test_naming_none_of_the_project_s_languages_leaves_no_run(self) -> None:
        self.assertEqual(self._runs("actions"), ([], [self.C_FAMILY, ("Python",)]))

    def test_naming_all_of_them_leaves_no_inert_run(self) -> None:
        self.assertEqual(self._runs("cpp, python"), ([self.C_FAMILY, ("Python",)], []))

    def test_the_inert_run_is_where_the_analysis_is(self) -> None:
        with temp_project({**CPP, **PYTHON, **_scanned(_init("python"))}) as root:
            facts = make_context(root).facts
        [ran] = facts.where(ToolRun, tool="CodeQL")
        [inert] = facts.where(InertRun, tool="CodeQL")
        self.assertEqual((inert.job, inert.origin), (f"{GITHUB_WORKFLOW}:scan", ran.origin))
        self.assertEqual((inert.origin.path, inert.origin.at), (GITHUB_WORKFLOW, ("jobs", "scan", "steps", 1)))

    def test_a_job_s_languages_are_those_its_own_init_step_names(self) -> None:
        files = {**CPP, **PYTHON, **_jobs(cpp=[_init("cpp"), ANALYZE], python=[_init("python"), ANALYZE])}
        with temp_project(files) as root:
            facts = make_context(root).facts
        ran = {run.job.rpartition(":")[2]: tuple(sorted(run.languages)) for run in facts.where(ToolRun, tool="CodeQL")}
        self.assertEqual(ran, {"cpp": self.C_FAMILY, "python": ("Python",)})
        inert = {
            run.job.rpartition(":")[2]: tuple(sorted(run.languages)) for run in facts.where(InertRun, tool="CodeQL")
        }
        self.assertEqual(inert, {"cpp": ("Python",), "python": self.C_FAMILY})

    def test_codeql_has_no_command_to_suggest(self) -> None:
        """It runs as an action: how to run it is left empty."""
        with temp_project(PYTHON) as root:
            answers = aspect_answers(SECURITY, SCANS)("Python", make_context(root).facts)
        known = {tool.name: dict(tool.can) for tool in answers.units[0].known}
        self.assertEqual((known["CodeQL"], known["bandit"]), ({SCANS: ""}, {SCANS: "bandit -r ."}))

    def test_codeql_is_made_with_no_command_to_suggest(self) -> None:
        """Asked of the scanners as made here: each ecosystem makes its own once, when it is loaded."""
        how = {tool.name: tool.can[SECURITY][SCANS] for tool in multi_language_scanners(frozenset({"Python"}))}
        self.assertEqual((how["CodeQL"], how["semgrep"]), ("", "semgrep ci"))


if __name__ == "__main__":
    unittest.main()
