"""One analysis of a project, which every view renders: what was detected and how it was read, the results, the score,
and progress while it works."""

from __future__ import annotations

import dataclasses
import itertools
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from emptyproof.analysis import Analysis, Progress, RoleSummary, analyse, file_url, git_of
from emptyproof.core import Context, Options, Project
from emptyproof.named import read_named
from emptyproof.plugins import discover
from emptyproof.views import common
from tests.support import FIXTURES, make_context, temp_project
from tests.test_project import git

MIXED = {
    "CMakeLists.txt": "project(app CXX)\n",
    "src/main.cpp": "",
    "tests/test_main.cpp": "",
    "examples/demo.cpp": "",
    "scripts/release.py": "",
    "third_party/lib/lib.c": "",
}


def _analysis(files: dict[str, str], **options: object) -> Analysis:
    with temp_project(files) as root:
        # The test passes options of any type.
        return analyse(make_context(root), discover().checks, **options)  # type: ignore[arg-type]


def _named_roles(files: dict[str, str]) -> dict[str, RoleSummary]:
    """The roles of a project whose repository file is read, as the command line reads it."""
    with temp_project(files) as root:
        context = Context(Project(root, named=read_named(root)), discover().providers, Options())
        return {summary.role: summary for summary in analyse(context, discover().checks).roles}


class AnalysisTests(unittest.TestCase):
    def test_it_holds_the_structure_facts_reports_and_score(self) -> None:
        analysis = _analysis(MIXED)
        if analysis.structure is None:
            self.fail("not read")
        self.assertEqual(sorted(analysis.structure.languages), ["C++", "Python"])
        self.assertTrue(analysis.facts.all)
        self.assertEqual({report.check.name for report in analysis.reports}, {c.name for c in discover().checks})
        self.assertIsNotNone(analysis.score)
        self.assertGreater(analysis.seconds, 0)

    def test_it_lists_what_git_ignores_and_takes_the_time_since_it_started(self) -> None:
        clock = mock.Mock(perf_counter=mock.Mock(side_effect=itertools.count(1000.0)))
        with temp_project({"pyproject.toml": "[project]\nname = 'app'\n", ".gitignore": "debug.log\n"}) as root:
            git(root, "init", "-q")
            (root / "debug.log").write_text("x\n")
            with mock.patch("emptyproof.analysis.time", clock):
                analysis = analyse(make_context(root), discover().checks)
        self.assertEqual(analysis.ignored, ("debug.log",))
        # The clock ticks one second a reading: the run took as many as it read the clock after starting.
        self.assertEqual(analysis.seconds, clock.perf_counter.call_count - 1)

    def test_the_score_can_be_left_out(self) -> None:
        self.assertIsNone(_analysis(MIXED, scored=False).score)

    def test_each_extraction_stage_is_timed_with_what_it_found(self) -> None:
        stages = {stage.name: stage for stage in _analysis(MIXED).stages}
        self.assertIn("the project's structure", stages)
        self.assertIn("the tool runs", stages)
        self.assertGreater(stages["the project's structure"].found, 0)
        self.assertTrue(all(stage.seconds >= 0 for stage in stages.values()))

    def test_the_settings_stage_counts_only_what_it_adds(self) -> None:
        stages = {stage.name: stage for stage in _analysis({"src/a.cpp": "int a;\n"}).stages}
        self.assertEqual(stages["the settings"].found, 0)
        self.assertGreater(stages["the project's structure"].found, 0)

    def test_the_code_in_each_detected_role_is_summarised(self) -> None:
        roles = {summary.role: summary for summary in _analysis(MIXED).roles}
        # Product first, then by name, vendored last.
        self.assertEqual(list(roles), ["product", "example", "test", "tooling", "vendored"])
        self.assertEqual(
            roles["test"],
            RoleSummary(
                role="test",
                directories=("tests",),
                files=1,
                languages=("C++",),
                auxiliary=True,
                named="tests are, automatically",
            ),
        )
        self.assertEqual(roles["tooling"].languages, ("Python",))
        self.assertEqual(roles["vendored"].directories, ("third_party",))

    def test_a_role_summary_s_data_names_each_part(self) -> None:
        """The JSON report's roles: what is auxiliary, by what, and the part named, the rest to name (#714)."""
        whole = _named_roles({**MIXED, ".emptyproof.toml": '[auxiliary]\n"examples" = "x"\n'})["example"]
        self.assertEqual(
            whole.as_dict(),
            {
                "role": "example",
                "directories": ["examples"],
                "files": 1,
                "languages": ["C++"],
                "auxiliary": True,
                "named": ".emptyproof.toml names it",
                "part": [],
                "kept": False,
                "suggestion": None,
            },
        )
        part = _named_roles({**MIXED, "demo/d.cpp": "", ".emptyproof.toml": '[auxiliary]\n"examples" = "x"\n'})
        found = part["example"].as_dict()
        self.assertEqual((found["auxiliary"], found["part"], found["named"]), (False, ["examples"], whole.named))
        product = part["product"].as_dict()
        self.assertEqual((product["named"], product["part"], product["kept"]), ("", [], False))

    def test_a_role_named_by_language_or_outside_primary_says_so(self) -> None:
        """`--auxiliary python` names the tooling's Python; `--primary src` leaves the rest outside it (#714)."""
        with temp_project(MIXED) as root:
            by_language = analyse(make_context(root, auxiliary=("python",)), discover().checks).roles
            outside = analyse(make_context(root, primary=("src/",)), discover().checks).roles
        self.assertEqual({found.role: found.named for found in by_language}["tooling"], "--auxiliary names it")
        self.assertEqual({found.role: found.named for found in outside}["example"], "outside --primary src/")

    def test_code_named_by_language_the_failsafe_keeps_suggests_nothing(self) -> None:
        """Its language names it, so the failsafe, not a missing name, keeps it product."""
        files = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "int a;\n", "scripts/release.py": "x = 1\n"}
        with temp_project(files) as root:
            found = analyse(make_context(root, auxiliary=("python",)), discover().checks).roles
        tooling = {summary.role: summary for summary in found}["tooling"]
        self.assertEqual((tooling.auxiliary, tooling.kept, tooling.suggestion), (False, True, None))

    def test_a_role_suggests_the_repository_file_entry_that_judges_it_as_auxiliary(self) -> None:
        """Section 3 (#714): code is named auxiliary in .emptyproof.toml; tests are auxiliary already."""
        roles = {summary.role: summary for summary in _analysis(MIXED).roles}
        self.assertEqual(
            roles["example"].suggestion,
            f'naming "{roles["example"].directories[0]}" under [auxiliary] in .emptyproof.toml',
        )
        self.assertTrue(roles["test"].auxiliary)
        self.assertIsNone(roles["test"].suggestion)
        self.assertIsNone(roles["product"].suggestion)
        self.assertIsNone(roles["vendored"].suggestion)

    def test_a_role_the_repository_file_names_is_auxiliary_by_it(self) -> None:
        """#714: code named under [auxiliary] in .emptyproof.toml is judged so, and says by what."""
        roles = _named_roles({**MIXED, ".emptyproof.toml": '[auxiliary]\n"examples" = "demonstrations"\n'})
        self.assertTrue(roles["example"].auxiliary)
        self.assertIsNone(roles["example"].suggestion)
        self.assertEqual(roles["example"].named, ".emptyproof.toml names it")
        judged = common.role_judgement(roles["example"])
        self.assertEqual(judged, "judged as auxiliary code (.emptyproof.toml names it)")

    def test_a_role_named_in_part_suggests_only_the_rest(self) -> None:
        """Naming part of a role's code leaves the role product: the card names the part, and suggests only the rest."""
        part = _named_roles({**MIXED, "demo/d.cpp": "", ".emptyproof.toml": '[auxiliary]\n"examples" = "x"\n'})
        self.assertFalse(part["example"].auxiliary)
        self.assertEqual(part["example"].suggestion, 'naming "demo" under [auxiliary] in .emptyproof.toml')
        self.assertEqual(
            common.role_judgement(part["example"]),
            'judged as the product but for "examples" (.emptyproof.toml names it); naming "demo" under'
            " [auxiliary] in .emptyproof.toml would judge the rest as auxiliary",
        )

    def test_named_code_the_failsafe_keeps_product_suggests_nothing(self) -> None:
        """Naming it is done: the card says the failsafe keeps it product."""
        kept = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "int a;\n", "examples/demo.cpp": "x;\n"}
        roles = _named_roles({**kept, ".emptyproof.toml": '[auxiliary]\n"examples" = "x"\n'})
        self.assertFalse(roles["example"].auxiliary)
        self.assertIsNone(roles["example"].suggestion)
        self.assertEqual(
            common.role_judgement(roles["example"]),
            "judged as the product: named auxiliary, but the failsafe keeps it product (see Named code)",
        )

    def test_a_role_already_named_auxiliary_suggests_nothing(self) -> None:
        with temp_project(MIXED) as root:
            analysis = analyse(make_context(root, auxiliary=("example",)), discover().checks)
        roles = {summary.role: summary for summary in analysis.roles}
        self.assertTrue(roles["example"].auxiliary)
        self.assertIsNone(roles["example"].suggestion)
        self.assertEqual(roles["example"].named, "--auxiliary names it")
        self.assertEqual(roles["test"].named, "tests are, automatically")

    def test_the_options_and_validator_version_are_recorded(self) -> None:
        analysis = _analysis(MIXED)
        self.assertEqual(analysis.options["allow_unknown"], False)
        self.assertRegex(analysis.validator, r"^\d+\.\d+")

    def test_an_extraction_failure_is_kept(self) -> None:
        with temp_project({"CMakeLists.txt": ""}) as root:
            context = make_context(root)
            context._extracted = None
            from emptyproof.core import ExtractionError

            context._extracted = ExtractionError("the CI configuration", ValueError("broken"))
            analysis = analyse(context, discover().checks)
        self.assertIn("the CI configuration", str(analysis.error))
        self.assertIsNone(analysis.score)

    def test_as_json(self) -> None:
        data = _analysis(MIXED).as_dict()
        self.assertEqual(
            set(data),
            {
                "project",
                "validator",
                "options",
                "seconds",
                "stages",
                "structure",
                "roles",
                "results",
                "score",
                "git",
                "about",
            },
        )
        json.dumps(data)

    def test_the_json_names_the_project_rounds_the_time_and_holds_the_structure_and_score(self) -> None:
        analysis = dataclasses.replace(_analysis(MIXED), seconds=1.23456)
        data = analysis.as_dict()
        self.assertEqual(data["project"], {"name": analysis.name, "path": str(analysis.project)})
        self.assertEqual(data["seconds"], 1.235)
        assert analysis.structure is not None and analysis.score is not None  # noqa: S101 - narrows for mypy
        self.assertEqual((data["structure"], data["score"]), (analysis.structure.as_dict(), analysis.score.as_dict()))
        bare = dataclasses.replace(analysis, structure=None, score=None).as_dict()
        self.assertEqual((bare["structure"], bare["score"]), (None, None))


# Every extraction stage, in order.
_STAGES = [
    "the project's structure",
    "the data files",
    "the repository",
    "the history",
    "the test files",
    "the CI configuration",
    "the CI commands",
    "the CI jobs",
    "the units CI tests",
    "local automation",
    "the settings",
    "the copyright holders",
    "the tests CI selects",
    "what configuration turns off",
    "the tool runs",
    "the suppressions",
]


class ProgressTests(unittest.TestCase):
    def test_the_stages_and_checks_are_reported_as_they_start_and_end(self) -> None:
        events: list[Progress] = []
        with temp_project(MIXED) as root:
            analyse(make_context(root), discover().checks[:3], progress=events.append)
        kinds = [(event.kind, event.done) for event in events]
        self.assertEqual(kinds[0], ("stage", False))
        self.assertIn(("stage", True), kinds)
        self.assertEqual(
            [event.name for event in events if event.kind == "check" and event.done],
            [check.name for check in discover().checks[:3]],
        )
        finished = [event for event in events if event.kind == "check" and event.done]
        self.assertEqual([event.total for event in finished], [3, 3, 3])
        self.assertEqual([event.index for event in finished], [1, 2, 3])

    def test_progress_of_the_fixture_extraction_is_reported_once(self) -> None:
        events: list[Progress] = []
        with temp_project(MIXED) as root:
            context = make_context(root)
            context.observe(events.append)
            _ = context.facts
            _ = context.facts
        self.assertEqual(sum(1 for event in events if event.kind == "stage" and not event.done), 16)

    def test_what_configuration_turns_off_is_read_before_the_tool_runs_each_stage_counting_its_own(self) -> None:
        """A rule off for some paths keeps them from the tool runs (#962); the suppressions come last."""
        files = {
            "pyproject.toml": "[project]\nname = 'a'\n[tool.ruff.lint.per-file-ignores]\n'a/*' = ['B006']\n",
            "a/x.py": "x = 1  # noqa: E501\n",
        }
        events: list[Progress] = []
        with temp_project(files) as root:
            context = make_context(root)
            context.observe(events.append)
            facts = context.facts
        found = {event.name: event.found for event in events if event.kind == "stage" and event.done}
        self.assertEqual(list(found), _STAGES)
        # Each stage counts only the facts it adds.
        self.assertEqual(sum(found.values()), len(facts.all))
        # The `noqa` is ruff's and flake8's.
        self.assertEqual((found["what configuration turns off"], found["the suppressions"]), (1, 2))


def _git(root: Path, *arguments: str) -> None:
    subprocess.run([shutil.which("git") or "git", *arguments], cwd=root, check=True)  # noqa: S603 - tests


class GitTests(unittest.TestCase):
    def test_a_checkout_gives_its_commit_and_its_github_files(self) -> None:
        with temp_project({"main.py": ""}) as root:
            _git(root, "init", "-q")
            _git(root, "remote", "add", "origin", "git@github.com:o/r.git")
            _git(root, "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "m")
            analysis = analyse(make_context(root), ())
        self.assertRegex(analysis.git.commit or "", r"^[0-9a-f]{40}$")
        self.assertEqual(analysis.git.web, "https://github.com/o/r")
        self.assertEqual(
            file_url(analysis.git, "src/a.py:3"), f"https://github.com/o/r/blob/{analysis.git.commit}/src/a.py#L3"
        )

    def test_without_git_there_is_no_commit_and_no_links(self) -> None:
        with temp_project({"main.py": ""}) as root:
            analysis = analyse(make_context(root), ())
        self.assertIsNone(analysis.git.commit)
        self.assertIsNone(file_url(analysis.git, "main.py"))

    def test_a_git_that_can_not_run_gives_no_commit(self) -> None:
        from unittest import mock

        with temp_project({"main.py": ""}) as root, mock.patch("subprocess.run", side_effect=OSError("no git")):
            self.assertIsNone(git_of(root).commit)

    def test_https_remotes_and_the_fixture_name(self) -> None:
        from emptyproof.analysis import web_url

        self.assertEqual(web_url("https://github.com/o/r.git"), "https://github.com/o/r")
        self.assertEqual(web_url("https://gitlab.com/g/p"), "https://gitlab.com/g/p")
        for remote in ("git@github.com:o/r.git", "ssh://git@GitHub.com/o/r.git"):
            self.assertEqual(web_url(remote), "https://github.com/o/r")
        self.assertEqual(web_url("https://gitlab.com/group/sub/r.git"), "https://gitlab.com/group/sub/r")
        self.assertIsNone(web_url("/local/path"))
        analysis = analyse(make_context(FIXTURES / "well_configured_python", Options()), ())
        self.assertEqual(analysis.name, "well_configured_python")


if __name__ == "__main__":
    unittest.main()
