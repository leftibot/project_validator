"""The public library API (#975): one analysis, read as results, a score and reports, the same as the CLI's."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from collections.abc import Callable, Iterator
from pathlib import PurePosixPath
from unittest import mock

from emptyproof import __version__, api
from emptyproof.cli import main
from emptyproof.core import Context, ExtractionError, Options, Progress, Project
from tests.support import FIXTURES, temp_project
from tests.test_plugins import PLUGIN

PROJECT = FIXTURES / "well_configured_python"


def _scored(analysis: api.Analysis) -> api.Score:
    scored = api.score(analysis)
    if scored is None:
        raise AssertionError("the analysis has no score")
    return scored


def _cli(*arguments: str) -> str:
    """What `emptyproof ARGUMENTS PROJECT` prints."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
        main([*arguments, str(PROJECT)])
    return printed.getvalue()


class AnalysisTests(unittest.TestCase):
    analysis: api.Analysis

    @classmethod
    def setUpClass(cls) -> None:
        cls.analysis = api.analyse(PROJECT)

    def test_an_analysis_names_its_project_and_version(self) -> None:
        self.assertEqual((self.analysis.path, self.analysis.version, self.analysis.error), (PROJECT, __version__, None))

    def test_results_are_the_json_report_without_the_score(self) -> None:
        printed = json.loads(_cli("--format", "json"))
        found = api.results(self.analysis)
        self.assertEqual(found.as_dict(), printed)
        self.assertEqual(found.version, printed["version"])
        first = found.checks[0]
        self.assertEqual((first.check, first.status), (printed["results"][0]["check"], printed["results"][0]["status"]))

    def test_the_score_is_the_json_report_s(self) -> None:
        printed = json.loads(_cli("--format", "json", "--score"))["score"]
        scored = _scored(self.analysis)
        self.assertEqual(scored.as_dict(), printed)
        self.assertEqual((scored.version, scored.complete), (printed["version"], True))
        self.assertGreater(scored.percent, 0)
        self.assertIn("%", scored.summary)

    def test_each_format_renders_as_the_cli_prints_it(self) -> None:
        for format in api.FORMATS:
            with self.subTest(format=format):
                self.assertEqual(api.render(self.analysis, format), _cli("--format", format, "--color", "never"))
                self.assertEqual(
                    api.render(self.analysis, format, scored=True),
                    _cli("--format", format, "--color", "never", "--score"),
                )

    def test_the_default_format_is_text_ending_in_a_newline(self) -> None:
        shown = api.render(self.analysis)
        self.assertEqual(shown, api.render(self.analysis, "text"))
        self.assertTrue(shown.endswith("\n") and not shown.endswith("\n\n"), shown[-20:])

    def test_an_unknown_format_is_a_usage_error(self) -> None:
        with self.assertRaisesRegex(api.UsageError, "unknown format 'xml': one of text, markdown, json, html"):
            # A format the type rules out, as a caller without mypy may pass.
            api.render(self.analysis, "xml")  # type: ignore[arg-type]


class OptionsTests(unittest.TestCase):
    def test_only_and_skip_choose_the_checks_and_the_score_records_them(self) -> None:
        found = api.analyse(PROJECT, only=["license", "security-policy"], skip=["security-policy"])
        self.assertEqual([checked.check for checked in api.results(found).checks], ["license"])
        scored = _scored(found)
        self.assertEqual(
            # The JSON dict is typed as objects.
            scored.as_dict()["scope"]["command line"],  # type: ignore[index]
            {"--only": ["license", "security-policy"], "--skip": ["security-policy"]},
        )

    def test_an_unscored_analysis_has_no_score(self) -> None:
        self.assertIsNone(api.score(api.analyse(PROJECT, only=["license"], scored=False)))

    def test_progress_hears_each_stage_and_check(self) -> None:
        heard: list[Progress] = []
        api.analyse(PROJECT, only=["license"], progress=heard.append)
        self.assertIn(("check", "license", True), [(event.kind, event.name, event.done) for event in heard])
        self.assertTrue(any(event.kind == "stage" for event in heard))

    def test_options_it_cannot_use_are_usage_errors(self) -> None:
        refused: dict[str, Callable[[], object]] = {
            "is not a directory": lambda: api.analyse(PROJECT / "pyproject.toml"),
            "unknown check: nothing": lambda: api.analyse(PROJECT, only=["nothing"]),
            "--primary and --auxiliary cannot be given together": lambda: api.analyse(
                PROJECT, primary=["src"], auxiliary=["tests"]
            ),
            "--local-checks gone.sh is not a file of the project": lambda: api.analyse(PROJECT, local_checks="gone.sh"),
        }
        for said, call in refused.items():
            with self.subTest(said=said), self.assertRaises(api.UsageError) as raised:
                call()
            self.assertTrue(
                str(raised.exception) == said or str(raised.exception).endswith(f" {said}"), raised.exception
            )

    def test_a_refused_configuration_file_is_a_usage_error(self) -> None:
        with (
            temp_project({"a.py": "x = 1\n", ".emptyproof.toml": "[vendor]\n"}) as root,
            self.assertRaisesRegex(api.UsageError, r"^\.emptyproof\.toml: unknown table vendor"),
        ):
            api.analyse(root)

    def test_a_missing_dependency_is_a_usage_error(self) -> None:
        with (
            mock.patch("emptyproof.yaml_support.available", return_value=False),
            self.assertRaisesRegex(api.UsageError, "PyYAML"),
        ):
            api.analyse(PROJECT)

    def test_it_never_fetches_unless_asked(self) -> None:
        with _contexts_seen() as seen:
            api.analyse(PROJECT, only=["license"])
            api.analyse(PROJECT, only=["license"], fetch=True)
        self.assertEqual([options.fetch for _, options in seen], [False, True])

    def test_each_option_reaches_the_project_and_the_extraction(self) -> None:
        with temp_project({"a.py": "x = 1\n", "check.sh": "#!/bin/sh\n"}) as root, _contexts_seen() as seen:
            api.analyse(
                root,
                only=["license"],
                exclude=["build"],
                primary=["python"],
                max_file_size=7,
                allow_official_tags=True,
                allow_unknown=True,
                local_checks="check.sh",
            )
            api.analyse(root, only=["license"], auxiliary=["test"])
        (project, options), (other, _) = seen
        self.assertEqual(
            (project.excluded, project.primary, other.auxiliary),
            (frozenset({PurePosixPath("build")}), ("python",), ("test",)),
        )
        self.assertEqual(
            options,
            Options(max_file_size=7, allow_official_tags=True, allow_unknown=True, local_checks="check.sh"),
        )

    def test_an_unknown_code_name_is_a_usage_error(self) -> None:
        for given in ({"primary": ["nowhere"]}, {"auxiliary": ["nowhere"]}):
            with self.subTest(given=given), self.assertRaises(api.UsageError):
                # Either list option, given as a plain dict.
                api.analyse(PROJECT, only=["license"], **given)  # type: ignore[arg-type]

    def test_plugin_directories_add_their_checks(self) -> None:
        with temp_project({"readme.py": PLUGIN}) as plugins:
            found = api.analyse(PROJECT, only=["readme"], plugin_dirs=[plugins])
        self.assertEqual([checked.check for checked in api.results(found).checks], ["readme"])


class ExtractionErrorTests(unittest.TestCase):
    def test_a_failed_extraction_is_held_not_raised(self) -> None:
        def failing(project: object) -> Iterator[object]:
            raise ExtractionError("a CMake file", ValueError("unreadable"))

        with mock.patch("emptyproof.facts.structure.structure_facts", failing):
            found = api.analyse(PROJECT, only=["license"])
        self.assertIsInstance(found.error, ExtractionError)
        self.assertIn("a CMake file raised ValueError: unreadable", str(found.error))
        self.assertIsNone(api.score(found))
        self.assertEqual({checked.status for checked in api.results(found).checks}, {"UNKNOWN"})


@contextlib.contextmanager
def _contexts_seen() -> Iterator[list[tuple[Project, Options]]]:
    """The project and `Options` of each analysis started meanwhile."""
    seen: list[tuple[Project, Options]] = []
    real = Context

    def recorded(project: Project, providers: object, options: Options) -> object:
        seen.append((project, options))
        # The mock passes on what it is given.
        return real(project, providers, options)  # type: ignore[arg-type]

    with mock.patch("emptyproof.api.Context", side_effect=recorded):
        yield seen


if __name__ == "__main__":
    unittest.main()
