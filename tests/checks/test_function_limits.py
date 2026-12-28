from __future__ import annotations

import json
import unittest

from project_validator.checks.function_limits import function_limits
from project_validator.core import Result, Status
from project_validator.ecosystems import C_FAMILY
from project_validator.ecosystems.cpp import CXX
from project_validator.ecosystems.python import PYTHON
from project_validator.ecosystems.rust import RUST
from project_validator.facts import Facts
from project_validator.facts.limits import FUNCTION_LENGTH, LIMITS
from project_validator.policy.limits import judge_limits
from project_validator.questions.tooling import tool_answer
from tests.support import (
    BARE_PROJECT,
    CI_FILES,
    GITHUB_WORKFLOW,
    OUTSIDE_TRIGGER,
    UNSTRUCTURED_CI_FILES,
    WELL_CONFIGURED,
    WELL_CONFIGURED_PYTHON,
    WELL_CONFIGURED_RUST,
    c_family_layouts_built_with,
    ci_running,
    github_job,
    run_as,
    run_check,
    run_in_every_layout,
)

CLANG_TIDY = """\
Checks: '-*,readability-function-size'
CheckOptions:
  - key: readability-function-size.LineThreshold
    value: 80
"""
RUNS_CLANG_TIDY = github_job("x", "run-clang-tidy -p build")
HINT = (
    "consider running in CI: clang-tidy with readability-function-size and a LineThreshold in .clang-tidy "
    "or lizard --length 30"
)
LIZARD_HINT = "consider running in CI: lizard --length 30"
NEVER_LIMITED = Result.failed("function length is never limited", HINT)
CLANG_TIDY_WITHOUT_LIMIT = Result.failed(
    "CI runs clang-tidy, but its readability-function-size rule is off or has no limit; "
    "set readability-function-size with a LineThreshold or StatementThreshold in .clang-tidy",
    "set readability-function-size with a LineThreshold or StatementThreshold in .clang-tidy",
)
LIMITED_BY_CLANG_TIDY = Result.passed(
    "function length is limited with clang-tidy's readability-function-size (.clang-tidy)"
)
LIMITED_BY_LIZARD = Result.passed("function length is limited with lizard")


class FunctionLimitsTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, function_limits, files, c_family_layouts_built_with(function_limits, "CMake"))

    def test_applies_to_the_languages_its_limiters_measure(self) -> None:
        # Profiles and plugins add languages, so only the stable ones are pinned.
        self.assertLessEqual(C_FAMILY | {"Python", "Rust", "Go", "C#"}, function_limits.languages)
        # No known tool limits the length of F# functions.
        self.assertNotIn("F#", function_limits.languages)

    def test_fails_without_function_limits(self) -> None:
        self.assertEqual(self._run(BARE_PROJECT), NEVER_LIMITED)

    def test_passes_with_the_well_configured_fixture(self) -> None:
        self.assertEqual(self._run(WELL_CONFIGURED).status, Status.PASS)
        self.assertIn("clang-tidy's readability-function-size", self._run(WELL_CONFIGURED).message)

    def test_lizard_length_limits_in_any_spelling_count(self) -> None:
        for command in (
            "lizard src -L 60 -w",
            "lizard -L60",
            "lizard --length=60",
            "lizard --length 60",
            "lizard -Tnloc=40",
            "lizard -T length=60",
            "lizard --Threshold length=60",
            "lizard --Threshold=nloc=60",
            "python -m lizard -L 30",
            "lizard src \\\n  -L 60",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._run(github_job("x", command)), LIMITED_BY_LIZARD)

    def test_lizard_in_any_ci_counts(self) -> None:
        for provider in CI_FILES:
            with self.subTest(ci=provider):
                expected = Status.UNKNOWN if provider in OUTSIDE_TRIGGER else Status.PASS
                self.assertEqual(self._run(ci_running(provider, "lizard -L 60 src")).status, expected)

    def test_lizard_without_a_length_limit_does_not_count(self) -> None:
        # A limit that is no number (`-L many`) is unknown instead (#812).
        self.assertEqual(self._run(github_job("x", "lizard -L many")).status, Status.UNKNOWN)
        for command in ("lizard src", "lizard -l cpp src", "lizard -C 10 src", "lizard -T ccn=5"):
            with self.subTest(command=command):
                self.assertEqual(
                    self._run(github_job("x", command)),
                    Result.failed(
                        "CI runs lizard, but without a function length limit; set a --length limit",
                        "set a --length limit",
                    ),
                )

    def test_after_merge_too_a_run_without_a_limit_limits_nothing(self) -> None:
        """A run that sets no limit is no late limit (upstream #730): only one that sets a limit warns as late."""
        messages = {
            "lizard src": "CI runs lizard, but without a function length limit; set a --length limit",
            "lizard -L 60 src": "lizard runs only after merge",
        }
        for command, message in messages.items():
            with self.subTest(command=command):
                job = {"runs-on": "x", "steps": [{"run": command}]}
                late = {"on": {"push": {"branches": ["main"]}}, "jobs": {"lint": job}}
                self.assertEqual(self._run({GITHUB_WORKFLOW: json.dumps(late)}).message, message)

    def test_a_run_only_developers_make_is_no_run_of_cis(self) -> None:
        # Without a limit too, it is said to run outside CI, not to run in CI without one (upstream #730).
        for recipe in ("lizard src", "lizard -L 60 src"):
            with self.subTest(recipe=recipe):
                files = {"app.py": "print(1)\n", "Makefile": f"lint:\n\t{recipe}\n", **github_job("x", "echo built")}
                self.assertEqual(
                    run_check(function_limits, files).message,
                    "lizard runs only from make lint (Makefile), which CI never runs",
                )

    def test_a_run_developers_make_is_no_news_where_ci_runs_the_tool(self) -> None:
        # With a limit CI's run lacks too: CI runs the tool, so it is not said to run only outside it.
        for recipe in ("lizard src", "lizard -L 60 src"):
            with self.subTest(recipe=recipe):
                files = {"app.py": "print(1)\n", "Makefile": f"lint:\n\t{recipe}\n", **github_job("x", "lizard src")}
                result = run_check(function_limits, files)
                message = "CI runs lizard, but without a function length limit; set a --length limit"
                self.assertEqual((result.message, result.details), (message, ("set a --length limit",)))

    def test_what_ci_configuration_that_is_not_parsed_hides_is_an_error(self) -> None:
        for provider in UNSTRUCTURED_CI_FILES:
            with self.subTest(ci=provider):
                # (A command no layout expands: `make` builds CMake's targets where CMake configures in place.)
                result = self._run(ci_running(provider, "echo lint"))
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertEqual(
                    result.message,
                    "whether CI limits function length is unknown: some of what it runs could not be read",
                )

    def test_passes_when_cmake_runs_clang_tidy(self) -> None:
        cmake = {"CMakeLists.txt": "set(CMAKE_CXX_CLANG_TIDY clang-tidy)\n", **github_job("x", "cmake -B build")}
        result = self._run({".clang-tidy": CLANG_TIDY, **cmake})
        self.assertEqual(
            result,
            Result.passed("function length is limited with clang-tidy's readability-function-size (.clang-tidy)"),
        )

    def test_line_or_statement_thresholds_in_either_options_style_count(self) -> None:
        for clang_tidy in (
            CLANG_TIDY,
            "Checks: [readability-*]\nCheckOptions:\n  readability-function-size.StatementThreshold: '50'\n",
        ):
            with self.subTest(clang_tidy=clang_tidy):
                self.assertEqual(self._run({".clang-tidy": clang_tidy, **RUNS_CLANG_TIDY}), LIMITED_BY_CLANG_TIDY)

    def test_fails_when_nothing_runs_clang_tidy(self) -> None:
        self.assertEqual(
            self._run({".clang-tidy": CLANG_TIDY}),
            Result.failed(
                ".clang-tidy limits function length, but CI does not run clang-tidy's readability-function-size", HINT
            ),
        )

    def test_a_check_that_is_off_or_has_no_threshold_limits_nothing(self) -> None:
        for clang_tidy in (
            CLANG_TIDY.replace("'-*,readability-function-size'", "'-*,bugprone-*'"),
            CLANG_TIDY.replace("'-*,readability-function-size'", "'readability-*,-readability-function-size'"),
            CLANG_TIDY.replace("'-*,readability-function-size'", "''"),
            "Checks: 'readability-function-size'\n",
            "Checks: 'readability-function-size'\nCheckOptions:\n  readability-function-size.LineThreshold: -1\n",
            "CheckOptions:\n  readability-function-size.LineThreshold: 80\n",
            "Checks: 'readability-function-size'\nCheckOptions:\n  - key\n",
        ):
            with self.subTest(clang_tidy=clang_tidy):
                self.assertEqual(self._run({".clang-tidy": clang_tidy, **RUNS_CLANG_TIDY}), CLANG_TIDY_WITHOUT_LIMIT)

    def test_an_unreadable_clang_tidy_file_is_unknown(self) -> None:
        result = self._run({".clang-tidy": "Checks: [\n", **RUNS_CLANG_TIDY})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("not read: the clang-tidy settings", result.details[0])

    def test_a_language_no_known_tool_measures_is_skipped(self) -> None:
        answer = tool_answer(FUNCTION_LENGTH, LIMITS, "Lang", Facts(()), ())
        self.assertEqual(
            judge_limits(answer, allow_unknown=False),
            Result(status=Status.SKIP, message="no known tool limits the length of Lang functions"),
        )


class CommandLineSettingsTests(unittest.TestCase):
    """clang-tidy's settings given on its command line count as a .clang-tidy's do (upstream #792)."""

    CONFIG = (
        'run-clang-tidy -p build -config=\'{Checks: "readability-function-size", '
        "CheckOptions: {readability-function-size.LineThreshold: 50}}'"
    )

    def _run(self, files: dict[str, str]) -> Result:
        return run_in_every_layout(self, function_limits, files, c_family_layouts_built_with(function_limits, "CMake"))

    def test_a_config_on_the_command_line_limits_function_length(self) -> None:
        result = self._run(github_job("x", self.CONFIG))
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("clang-tidy's readability-function-size", result.message)

    def test_checks_on_the_command_line_are_added_to_the_file_s(self) -> None:
        options = "CheckOptions:\n  - key: readability-function-size.LineThreshold\n    value: 80\n"
        files = {".clang-tidy": f"Checks: '-*,bugprone-*'\n{options}"}
        on = self._run({**files, **github_job("x", "run-clang-tidy -p build -checks=readability-function-size")})
        self.assertEqual(on.status, Status.PASS)
        off = self._run(
            {".clang-tidy": CLANG_TIDY, **github_job("x", "run-clang-tidy -p build -checks=-readability-*")}
        )
        self.assertEqual(off, CLANG_TIDY_WITHOUT_LIMIT)

    def test_a_config_replaces_the_file_s_options(self) -> None:
        for config in (
            '{Checks: "readability-function-size"}',
            '{Checks: "readability-function-size", CheckOptions: {a.B: 1}}',
        ):
            with self.subTest(config=config):
                steps = github_job("x", f"run-clang-tidy -p build --config='{config}'")
                self.assertEqual(self._run({".clang-tidy": CLANG_TIDY, **steps}), CLANG_TIDY_WITHOUT_LIMIT)

    def test_a_config_file_on_the_command_line_replaces_the_file_s(self) -> None:
        """`--config-file=` reads the file it names, not a `.clang-tidy`."""
        lax = CLANG_TIDY.replace("readability-function-size'", "bugprone-*'")
        steps = github_job("x", "run-clang-tidy -p build --config-file=tidy/ci.yaml")
        self.assertEqual(self._run({".clang-tidy": CLANG_TIDY, "tidy/ci.yaml": lax, **steps}), CLANG_TIDY_WITHOUT_LIMIT)
        self.assertEqual(self._run({".clang-tidy": lax, "tidy/ci.yaml": CLANG_TIDY, **steps}).status, Status.PASS)
        # Named with one dash, and from where the run is.
        for line in (
            "run-clang-tidy -p build -config-file=tidy/ci.yaml",
            "cd tidy && clang-tidy --config-file=ci.yaml",
        ):
            with self.subTest(line=line):
                files = {".clang-tidy": lax, "tidy/ci.yaml": CLANG_TIDY, **github_job("x", line)}
                self.assertEqual(self._run(files).status, Status.PASS)

    def test_a_config_file_that_is_not_read_gives_no_settings(self) -> None:
        """A named file that is missing or not known gives none: the root `.clang-tidy` does not count (#815)."""
        for named in ("ci/tidy.yaml", "$CFG"):
            with self.subTest(named=named):
                steps = github_job("x", f"run-clang-tidy -p build --config-file={named}")
                self.assertEqual(self._run({".clang-tidy": CLANG_TIDY, **steps}), CLANG_TIDY_WITHOUT_LIMIT)

    def test_each_run_s_settings_count_whichever_file_limits(self) -> None:
        lax = CLANG_TIDY.replace("readability-function-size'", "bugprone-*'")
        steps = github_job("x", "run-clang-tidy -p build", "run-clang-tidy -p build --config-file=tidy/ci.yaml")
        for root, named in ((CLANG_TIDY, lax), (lax, CLANG_TIDY)):
            with self.subTest(root_limits=root is CLANG_TIDY):
                self.assertEqual(self._run({".clang-tidy": root, "tidy/ci.yaml": named, **steps}).status, Status.PASS)

    def test_checks_on_the_command_line_are_added_to_the_named_file_s(self) -> None:
        lax = CLANG_TIDY.replace("readability-function-size'", "bugprone-*'")
        line = "run-clang-tidy -p build --config-file=tidy/ci.yaml -checks=readability-function-size"
        result = self._run({"tidy/ci.yaml": lax, **github_job("x", line)})
        self.assertEqual(result.status, Status.PASS)
        # A file that is not there gives no options.
        missing = {".clang-tidy": lax, **github_job("x", line.replace("tidy/ci.yaml", "none.yaml"))}
        self.assertEqual(self._run(missing), CLANG_TIDY_WITHOUT_LIMIT)

    def test_one_run_that_limits_function_length_is_enough(self) -> None:
        other = "run-clang-tidy -p build --config='{Checks: \"-*,bugprone-*\"}'"
        self.assertEqual(self._run(github_job("x", self.CONFIG, other)).status, Status.PASS)
        off = "run-clang-tidy -p build -checks=-readability-*"
        self.assertEqual(
            self._run({".clang-tidy": CLANG_TIDY, **github_job("x", "run-clang-tidy -p build", off)}).status,
            Status.PASS,
        )

    def test_checks_on_the_command_line_take_no_options_of_a_nested_file(self) -> None:
        nested = {"sub/.clang-tidy": CLANG_TIDY.replace("readability-function-size'", "bugprone-*'")}
        steps = github_job("x", "run-clang-tidy -p build -checks=readability-function-size")
        self.assertEqual(self._run({**nested, **steps}), CLANG_TIDY_WITHOUT_LIMIT)


class OtherLanguageFunctionLimitsTests(unittest.TestCase):
    NEVER_LIMITED = Result.failed("function length is never limited", LIZARD_HINT)

    def test_a_lizard_length_limit_passes(self) -> None:
        for ecosystem in (PYTHON, RUST):
            for provider in CI_FILES:
                with self.subTest(ecosystem=ecosystem.label, ci=provider):
                    result = run_as(self, function_limits, ci_running(provider, "lizard --length 30 src"), ecosystem)
                    if provider in OUTSIDE_TRIGGER:
                        self.assertEqual(result.status, Status.UNKNOWN)
                    else:
                        self.assertEqual(result, LIMITED_BY_LIZARD)

    def test_fails_without_a_lizard_length_limit(self) -> None:
        for ecosystem in (PYTHON, RUST):
            for command in ("pytest", "cargo clippy"):
                with self.subTest(ecosystem=ecosystem.label, command=command):
                    self.assertEqual(
                        run_as(self, function_limits, github_job("x", command), ecosystem), self.NEVER_LIMITED
                    )

    def test_clang_tidy_does_not_count(self) -> None:
        files = {".clang-tidy": CLANG_TIDY, **RUNS_CLANG_TIDY}
        self.assertEqual(run_as(self, function_limits, files, PYTHON), self.NEVER_LIMITED)

    def test_well_configured_projects_pass(self) -> None:
        for ecosystem, files in ((PYTHON, WELL_CONFIGURED_PYTHON), (RUST, WELL_CONFIGURED_RUST)):
            with self.subTest(ecosystem=ecosystem.label):
                self.assertEqual(run_as(self, function_limits, dict(files), ecosystem), LIMITED_BY_LIZARD)


class MixedLanguageFunctionLimitsTests(unittest.TestCase):
    def test_every_language_needs_a_limit_and_findings_are_labelled(self) -> None:
        result = run_as(self, function_limits, dict(WELL_CONFIGURED), CXX, PYTHON)
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(
            result.message,
            "C++: function length is limited with clang-tidy's readability-function-size (.clang-tidy); "
            "Python: function length is never limited",
        )

    def test_one_lizard_length_limit_covers_every_language(self) -> None:
        result = run_as(self, function_limits, github_job("x", "lizard -L 30"), CXX, PYTHON)
        # The same result for every ecosystem is said once, naming both (#738).
        expected = (LIMITED_BY_LIZARD.status, f"C++ and Python: {LIMITED_BY_LIZARD.message}")
        self.assertEqual((result.status, result.message), expected)
