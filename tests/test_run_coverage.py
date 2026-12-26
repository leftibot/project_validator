"""Which files each tool run reaches (upstream #333): the paths its command names, else its whole directory.

A gate whose runs reach only part of the product's code is filled by that share and names the folders missed.
"""

from __future__ import annotations

import json
import unittest

from project_validator.analysis import Analysis, analyse
from project_validator.checks.code_formatting import code_formatting
from project_validator.checks.coverage import coverage
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.type_checking import type_checking
from project_validator.core import Check, Options, Result, Status
from project_validator.facts.analysis import ANALYSIS
from project_validator.facts.file_lists import Listed, listed, substituted
from project_validator.facts.structure import SourceFile
from project_validator.facts.tools import InertRun, ToolRun, known_tools
from project_validator.judging import labelled
from project_validator.questions.tooling import tool_answer
from project_validator.views import html, text, tui
from tests.support import GITHUB_WORKFLOW, PUSH_TO_MAIN, github_job, make_context, product_result, temp_project

LINES = "x = 1\n"
LATE_COVERAGE = "pytest-cov runs only after merge"
PYTHON = {
    "pyproject.toml": "[project]\nname = 'app'\n",
    "app/__init__.py": LINES * 30,
    "plugins/extra.py": LINES * 10,
    "scripts/release.py": LINES * 20,
    "tests/test_app.py": LINES * 50,
}


def _run(
    *steps: str, files: dict[str, str] | None = None, check: Check = static_analysis, allow_unknown: bool = False
) -> Result:
    """The check's result for the product's code: its tests are judged in a place of their own (#714)."""
    with temp_project({**(files or PYTHON), **github_job("ubuntu-latest", *steps)}) as root:
        return product_result(check.run(make_context(root, Options(allow_unknown=allow_unknown))))


def _workflow(*steps: str, on: object = None) -> str:
    return github_job("ubuntu-latest", *steps, on=on)[GITHUB_WORKFLOW]


def _paths(line: str, tool: str = "ruff check", files: dict[str, str] | None = None) -> tuple[str, ...]:
    with temp_project({**(files or PYTHON), **github_job("ubuntu-latest", line)}) as root:
        [run] = make_context(root).facts.where(ToolRun, tool=tool)
    return run.paths


class LinesTests(unittest.TestCase):
    def test_a_source_file_records_its_lines(self) -> None:
        with temp_project({**PYTHON, "app/last.py": "a = 1\nb = 2"}) as root:
            lines = {source.path: source.lines for source in make_context(root).facts.of(SourceFile)}
        self.assertEqual((lines["app/__init__.py"], lines["app/last.py"], lines["plugins/extra.py"]), (30, 2, 10))

    def test_vendored_code_is_not_counted(self) -> None:
        with temp_project({**PYTHON, "vendor/six.py": LINES * 100}) as root:
            lines = {source.path: source.lines for source in make_context(root).facts.of(SourceFile)}
        self.assertEqual(lines["vendor/six.py"], 0)


class PathTests(unittest.TestCase):
    def test_a_run_covers_the_paths_its_command_names(self) -> None:
        for line, expected in (
            ("ruff check app/", ("app",)),
            ("ruff check app plugins/extra.py", ("app", "plugins/extra.py")),
            ("ruff check 'plugins/*.py'", ("plugins/*.py",)),
            ("ruff check .", (".",)),  # its whole directory
            ("ruff check", ()),
            ("ruff check --config ruff.toml", ()),
            ("ruff check pyproject.toml", ()),  # another language's file: reaches none of these
        ):
            with self.subTest(line=line):
                with temp_project({**PYTHON, **github_job("ubuntu-latest", line)}) as root:
                    [run] = make_context(root).facts.where(ToolRun, tool="ruff check")
                self.assertEqual(run.paths, expected)


_BOUNDED = """not read: what ruff check reaches: its files are the files `{lists}` lists
whether a run reaches app/ is not known (30 lines, 50% of the Python lines)
whether a run reaches plugins/ is not known (10 lines, 17% of the Python lines)
no run reaches scripts/ (20 lines, 33% of the Python lines)
make its runs reach scripts/ too"""


def _bounded(line: str) -> list[str]:
    """What is said of a run whose files are an unread part of a listing."""
    return [str(detail) for detail in _run(line).details]


class AuxiliaryReachTests(unittest.TestCase):
    def test_a_run_in_the_auxiliary_folder_reaches_its_code(self) -> None:
        """`ruff check .` in scripts/, named auxiliary: it reaches all of that code, before merge or after."""
        files = {"CMakeLists.txt": "project(app CXX)\n", "src/main.cpp": "", "scripts/release.py": "import sys\n"}
        step = {"run": "ruff check .", "working-directory": "scripts"}
        for on, field in (("pull_request", "reach"), ({"push": {"branches": ["main"]}}, "late_reach")):
            workflow = {"on": on, "jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [step]}}}
            with self.subTest(on=on), temp_project({**files, GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
                facts = make_context(root, auxiliary=("tooling",)).facts
                answer = tool_answer(ANALYSIS, "checks", "Python", facts, known_tools(), auxiliary=("tooling",))
                self.assertIsNone(getattr(answer, field))

    def test_runs_that_cannot_fail_or_run_late_reach_the_named_code_they_run_on(self) -> None:
        """Half of scripts/ (named tooling, beside more product Python than the failsafe allows): a run that cannot fail
        CI and one after merge are measured on it."""
        files = {
            "CMakeLists.txt": "project(app CXX)\n",
            "src/main.cpp": "",
            "src/app.py": LINES * 10,
            "scripts/a.py": LINES,
            "scripts/b.py": LINES,
        }
        for on, line, field in (
            ("pull_request", "ruff check a.py || true", "advisory_reach"),
            ({"push": {"branches": ["main"]}}, "ruff check a.py", "late_reach"),
        ):
            step = {"run": line, "working-directory": "scripts"}
            workflow = {"on": on, "jobs": {"lint": {"runs-on": "ubuntu-latest", "steps": [step]}}}
            with self.subTest(field=field), temp_project({**files, GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
                facts = make_context(root, auxiliary=("tooling",)).facts
                answer = tool_answer(ANALYSIS, "checks", "Python", facts, known_tools(), auxiliary=("tooling",))
                self.assertEqual(getattr(answer, field).share, 0.5)


class FileListTests(unittest.TestCase):
    """Files listed by `find` or `git ls-files` (via xargs, `-exec` or substitution) are what a run reaches (#333)."""

    def test_a_substitution_of_only_ordering_commands_lists_no_files(self) -> None:
        for word in ("$(sort list.txt)", "$(sort list.txt | uniq)"):
            with self.subTest(word=word):
                self.assertEqual(substituted(word, "."), Listed(unread="no files"))

    def test_a_listing_command_names_the_paths_it_lists(self) -> None:
        for line, expected in (
            ("git ls-files '*.py' | xargs ruff check", ("*.py",)),
            ("git ls-files -z -- 'app/*.py' | xargs -0 ruff check", ("app/*.py",)),
            ("ruff check $(git ls-files '*.py')", ("*.py",)),
            ("cd app && ruff check $(git ls-files '*.py')", ("app/*.py",)),  # listed in the folder it runs in
            ("find app plugins -name '*.py' | xargs ruff check", ("app/*.py", "plugins/*.py")),
            ("find . -type f -name '*.py' -print0 | xargs -0 -n 50 ruff check", ("*.py",)),
            ("find . \\( -name '*.py' -o -name '*.pyi' \\) | xargs ruff check", ("*.py", "*.pyi")),
            ("find app -name '*.py' -exec ruff check {} +", ("app/*.py",)),
            ("ruff check $(find plugins -name '*.py')", ("plugins/*.py",)),
            (
                "ruff check $(find app plugins -name '*.py' -type f ! -path './x/*' | sort)",
                ("app/*.py", "plugins/*.py"),
            ),
            ("ruff check `git ls-files 'plugins/*.py'`", ("plugins/*.py",)),  # backquotes
            ("git ls-files | xargs ruff check", ()),  # every file: all of its scope
            ('for f in app/*.py; do ruff check "$f"; done', ("app/*.py",)),  # upstream #945
        ):
            with self.subTest(line=line):
                self.assertEqual(_paths(line), expected)

    def test_what_a_compound_command_pipes_is_not_read(self) -> None:
        line = "{ git ls-files '*.py'; } | xargs ruff check"
        with temp_project({**PYTHON, **github_job("ubuntu-latest", line)}) as root:
            [run] = make_context(root).facts.where(ToolRun, tool="ruff check")
        self.assertEqual(run.unread, "what its input lists")

    def test_find_exec_runs_its_command(self) -> None:
        files = {**PYTHON, "scripts/build.sh": "#!/bin/sh\necho\n"}
        self.assertEqual(
            _paths("find scripts -name '*.sh' -exec shellcheck {} \\;", "shellcheck", files), ("scripts/*.sh",)
        )

    def test_what_find_leaves_out_is_not_reached(self) -> None:
        result = _run("find . -name '*.py' -not -path './plugins/*' | xargs ruff check")
        self.assertAlmostEqual(result.reached, 50 / 60, msg=result)
        self.assertAlmostEqual(
            _run("find . -name '*.py' ! -path '*/plugins/*' -print0 | xargs -0 ruff check").reached, 50 / 60
        )

    def test_a_listing_it_cannot_follow_is_not_known(self) -> None:
        for line in (
            "find . -newer stamp -name '*.py' | xargs ruff check",
            "git ls-files -m | xargs ruff check",
            "ruff check $(cd app; ls)",  # not one pipeline: its output is not followed
        ):
            with self.subTest(line=line):
                self.assertEqual(_run(line).status, Status.UNKNOWN)

    def test_the_changed_files_of_some_folders_reach_nothing_outside_them(self) -> None:
        """Upstream #787: `git diff --name-only … <paths>` lists at most the files under the paths. Which of them is
        not known; no file outside them is reached."""
        for line, lists in (
            (
                "git diff -z --diff-filter=AM --name-only HEAD^ HEAD app/ plugins/ | xargs -0 ruff check",
                "git diff -z --diff-filter=AM --name-only HEAD^ HEAD app/ plugins/",
            ),
            (
                "git diff --name-only origin/main -- app plugins | xargs ruff check",
                "git diff --name-only origin/main -- app plugins",
            ),
            (
                "ruff check $(git diff --name-only HEAD~1 -- app plugins)",
                "git diff --name-only HEAD~1 -- app plugins",
            ),
        ):
            with self.subTest(line=line):
                self.assertEqual(_paths(line), ("app", "plugins"))
                self.assertEqual(_bounded(line), _BOUNDED.format(lists=lists).splitlines())

    def test_changed_files_with_no_path_of_the_project_may_be_any(self) -> None:
        for line in (
            "git diff --name-only HEAD^ HEAD | xargs ruff check",
            "git diff --name-only main app | xargs ruff check",  # `app` may be a revision
            "git diff HEAD^ HEAD app/ | xargs ruff check",  # no list of names
            "git log --name-only HEAD^ HEAD app/ | xargs ruff check",
        ):
            with self.subTest(line=line):
                said = [str(detail) for detail in _run(line).details]
                self.assertIn("whether a run reaches scripts/ is not known (20 lines, 33% of the Python lines)", said)

    def test_the_paths_of_a_list_of_changed_files_bound_it(self) -> None:
        # A path after `--` that is not there still bounds the list: it lists nothing.
        self.assertEqual(_paths("git diff --name-only HEAD -- gone | xargs ruff check"), ("gone",))
        # Without `--`, the words from the first that ends in `/` are paths.
        self.assertEqual(_paths("git diff --name-only HEAD app/ -z plugins | xargs -0 ruff check"), ("app", "plugins"))
        self.assertEqual(_paths("git diff app/ --name-only | xargs ruff check"), ("app",))
        self.assertEqual(_paths("git diff --name-only HEAD -- app app/ | xargs ruff check"), ("app",))
        # The paths the run names itself are within its bound, and what an earlier listing leaves out is outside it.
        self.assertEqual(_paths("ruff check scripts $(git diff --name-only HEAD -- app)"), ("scripts", "app"))
        files = {**PYTHON, "app/made/x.py": LINES * 10}
        earlier = "ruff check $(find app -name '*.py' -not -path 'app/made/*') $(git diff --name-only HEAD -- plugins)"
        said = [str(detail) for detail in _run(earlier, files=files).details]
        self.assertIn("no run reaches app/made/ (10 lines, 14% of the Python lines)", said)
        # A list of any file bounds nothing, whatever the run names beside it.
        for line in (
            "git diff --name-only HEAD -- . | xargs ruff check",
            "ruff check app $(git diff --name-only HEAD)",
        ):
            with self.subTest(line=line):
                self.assertEqual(_paths(line), ())
                self.assertIn("whether a run reaches scripts/ is not known", "\n".join(_bounded(line)))
        # A pathspec is taken from where the command runs.
        self.assertEqual(_paths("cd plugins && git diff --name-only HEAD -- . | xargs ruff check"), ("plugins",))

    def test_a_grep_after_a_listing_keeps_what_the_listing_bounds(self) -> None:
        """Upstream #787: `grep` only drops lines of the list, so which files are left is not known, and none
        outside the list is reached."""
        for line, lists in (
            ("git ls-files app plugins | grep -v extra | xargs ruff check", "grep -v extra"),
            ("find app plugins -name '*.py' | /bin/grep -E x | sort | xargs ruff check", "/bin/grep -E x"),
            ("ruff check $(find app plugins -type f | egrep -v x | fgrep y)", "egrep -v x"),
            (
                "git diff --name-only HEAD^ HEAD app/ plugins/ | grep -z -E '[.]py$' | xargs -0 ruff check",
                "git diff --name-only HEAD^ HEAD app/ plugins/",
            ),
        ):
            with self.subTest(line=line):
                self.assertEqual(_bounded(line), _BOUNDED.format(lists=lists).splitlines())
        # What the listing leaves out stays out.
        left_out = _bounded("find . -name '*.py' -not -path './plugins/*' | grep -v x | xargs ruff check")
        self.assertIn("no run reaches plugins/ (10 lines, 17% of the Python lines)", left_out)
        self.assertIn("whether a run reaches scripts/ is not known (20 lines, 33% of the Python lines)", left_out)

    def test_a_grep_after_what_bounds_nothing_lists_what_is_not_known(self) -> None:
        # A listing of every file bounds nothing, and a grep of no listing lists what is not known.
        for line, lists in (
            ("git ls-files | grep -v x | xargs ruff check", "grep -v x"),
            ("cat files.txt | grep -v x | xargs ruff check", "cat files.txt"),
            ("grep -rl x app | sort | xargs ruff check", "grep -rl x app"),
        ):
            with self.subTest(line=line):
                self.assertEqual(_paths(line), ())
                said = _bounded(line)
                self.assertEqual(said[0], _BOUNDED.format(lists=lists).splitlines()[0])
                self.assertIn("whether a run reaches scripts/ is not known", "\n".join(said))
        # The listing is taken from where the command runs.
        self.assertEqual(_paths("cd plugins && find . -type f | grep -v x | xargs ruff check"), ("plugins",))

    def test_a_variable_after_an_option_is_its_value_not_a_file_list(self) -> None:
        self.assertEqual(_paths("ruff check --config $CONFIG app"), ("app",))
        self.assertEqual(_run("ruff check --output-format=$FORMAT $FILES").status, Status.UNKNOWN)

    def test_what_the_corpus_showed_is_no_file_list(self) -> None:
        """Options holding a variable (`--ignore=$warnings`) and a non-variable `$` say nothing of a run's files."""
        for line in (
            "ruff check --ignore=$WARNINGS app plugins scripts",
            "ruff check -DX=${{ github.repository == 'a/b' }} .",
            "ruff check app plugins scripts '[.]py$'",
        ):
            with self.subTest(line=line):
                self.assertEqual(_run(line).status, Status.PASS)

    def test_an_option_before_the_subcommand_keeps_its_value(self) -> None:
        """In `cargo --config "${{ github.workspace }}/.cargo/ci.toml" clippy` the variable belongs to the option."""
        files = {"Cargo.toml": "[package]\nname = 'app'\nversion = '0.1.0'\n", "src/lib.rs": "pub fn a() {}\n" * 10}
        line = 'cargo --config "${{ github.workspace }}/ci.toml" clippy -- -D warnings'
        self.assertEqual(_run(line, files=files).status, Status.PASS)

    def test_a_listing_piped_over_lines_and_through_sort_is_followed(self) -> None:
        self.assertEqual(
            _paths("find app plugins \\\n  -name '*.py' -print0 |\n  xargs -0 ruff check"), ("app/*.py", "plugins/*.py")
        )
        self.assertEqual(_paths("find app -name '*.py' | sort | uniq | xargs ruff check"), ("app/*.py",))

    def test_input_xargs_reads_from_a_file_is_not_known(self) -> None:
        result = _run("xargs -a files.txt ruff check")
        self.assertIn("not read: what ruff check reaches: its files are what its input lists", result.details)

    def test_find_without_names_lists_its_folders(self) -> None:
        self.assertEqual(_paths("find app plugins -type f | xargs ruff check"), ("app", "plugins"))
        self.assertEqual(_paths("git ls-files . | xargs ruff check"), ())

    def test_a_listed_file_list_reaches_what_it_lists(self) -> None:
        self.assertEqual(_run("find app -name '*.py' | xargs ruff check").reached, 0.5)
        self.assertEqual(_run("git ls-files '*.py' | xargs ruff check").reached, 1.0)

    def test_listings_run_in_a_folder_name_paths_in_it(self) -> None:
        """`find` and `git ls-files` run in `sub` list paths in `sub`; tests `find` cannot read leave them unread."""
        vendor = ("sub/*/vendor/*", "sub/vendor/*")
        for line, directory, found in (
            ("git ls-files *.sh", "sub", Listed(paths=("sub/*.sh",))),
            ("find -name *.sh", "sub", Listed(paths=("*.sh",))),
            ("find . -not -path */vendor/* -name *.sh", "sub", Listed(paths=("sub/*.sh",), excluded=vendor)),
            ("find . -not -path */vendor/*", "sub", Listed(paths=("sub",), excluded=vendor)),
            ("find ! -path */vendor/* -name *.sh", ".", Listed(paths=("*.sh",), excluded=("*/vendor/*", "vendor/*"))),
            ("find .", ".", Listed()),
            ("find . -not -name *.py", ".", Listed(unread="the files `find . -not -name *.py` lists")),
            ("find . -path ./a/*", ".", Listed(unread="the files `find . -path ./a/*` lists")),
        ):
            with self.subTest(line=line):
                self.assertEqual(listed(tuple(line.split()), directory), found)


class InertRunTests(unittest.TestCase):
    def test_an_inert_run_is_placed_at_its_command_in_its_job(self) -> None:
        for step in ("ruff check nothing/", "ruff check --version"):
            with self.subTest(step=step):
                with temp_project({**PYTHON, **github_job("ubuntu-latest", "echo hi", step)}) as root:
                    [inert] = make_context(root).facts.of(InertRun)
                at = ("jobs", "build", "steps", 1, "run")
                placed = (inert.job, inert.origin.path, inert.origin.at)
                self.assertEqual(placed, (f"{GITHUB_WORKFLOW}:build", GITHUB_WORKFLOW, at))


class ShareTests(unittest.TestCase):
    def test_a_gate_whose_runs_miss_product_code_fails_keeping_the_share_they_reach(self) -> None:
        result = _run("ruff check app/ scripts/")
        self.assertEqual(result.status, Status.FAIL)
        self.assertAlmostEqual(result.reached, 50 / 60)
        self.assertIn("no run reaches plugins/ (10 lines, 17% of the Python lines)", result.details)

    def test_runs_together_cover_what_each_names(self) -> None:
        self.assertEqual(_run("ruff check app/ scripts/", "pylint plugins").reached, 1.0)

    def test_a_run_that_names_no_path_covers_its_whole_directory(self) -> None:
        result = _run("ruff check .")
        self.assertEqual((result.reached, result.details), (1.0, ()))

    def test_auxiliary_code_it_skips_takes_nothing_off(self) -> None:
        """A run that skips tests/ misses none of the product's code."""
        self.assertEqual(_run("ruff check app plugins scripts").reached, 1.0)

    def test_paths_that_are_not_known_are_an_error_unless_unknowns_are_allowed(self) -> None:
        """What a run given a variable reaches is unknown: neither all of the code nor none."""
        for line, why in (
            ("ruff check $CHANGED_FILES", "`$CHANGED_FILES`"),
            ("git diff --name-only HEAD~1 | xargs ruff check", "the files `git diff --name-only HEAD~1` lists"),
            ("ruff check $(git diff --name-only HEAD~1)", "the files `git diff --name-only HEAD~1` lists"),
        ):
            with self.subTest(line=line):
                result = _run(line)
                self.assertEqual(result.status, Status.UNKNOWN, result)
                self.assertIn(f"not read: what ruff check reaches: its files are {why}", result.details)
                allowed = _run(line, allow_unknown=True)
                self.assertEqual((allowed.status, allowed.reached), (Status.PASS, 1.0))

    def test_a_run_of_unknown_reach_beside_one_that_reaches_everything_is_no_error(self) -> None:
        self.assertEqual(_run("ruff check .", "ruff check $CHANGED_FILES").status, Status.PASS)

    def test_code_a_run_of_unknown_reach_could_not_reach_is_missed(self) -> None:
        """mypy's settings exclude plugins/, whatever files it is given."""
        files = {**PYTHON, "mypy.ini": "[mypy]\nexclude = ^plugins/\n"}
        result = _run("mypy $FILES", files=files, check=type_checking, allow_unknown=True)
        self.assertAlmostEqual(result.reached, 50 / 60)

    def test_a_build_file_in_the_language_takes_nothing_off(self) -> None:
        """setup.py is build code, not product code."""
        files = {**PYTHON, "setup.py": "from setuptools import setup\nsetup()\n"}
        self.assertEqual(_run("ruff check app plugins scripts", files=files).reached, 1.0)

    def test_globs_reach_what_they_match(self) -> None:
        self.assertEqual(_run("ruff check 'app/*.py' 'plugins/*.py' 'scripts/*.py'").reached, 1.0)

    def test_only_runs_that_enforce_the_gate_reach_code(self) -> None:
        """A formatter that only rewrites plugins/ enforces nothing there."""
        steps = ("ruff format plugins", "ruff format --check app scripts")
        self.assertAlmostEqual(_run(*steps, check=code_formatting).reached, 50 / 60)

    def test_a_test_runner_given_paths_is_not_judged_by_what_it_reaches(self) -> None:
        self.assertEqual(_run("pytest tests/test_app.py", check=tests_run).reached, 1.0)

    def test_results_folded_together_keep_each_share_by_its_lines(self) -> None:
        half, most = (Result(status=Status.PASS, message="", share=share) for share in (0.5, 0.75))
        folded = labelled({"a": half, "b": most}, {"a": 100, "b": 300})
        self.assertAlmostEqual(folded.reached, 0.25 * 0.5 + 0.75 * 0.75)

    def test_a_subcommand_is_no_path(self) -> None:
        """In `deno fmt --check`, `fmt` is the subcommand, not the fmt/ folder."""
        files = {"deno.json": "{}", "fmt/a.ts": LINES * 5, "lib/b.ts": LINES * 5}
        self.assertEqual(_run("deno fmt --check", files=files, check=code_formatting).reached, 1.0)

    def test_a_tools_configuration_takes_nothing_off(self) -> None:
        files = {**PYTHON, "noxfile.config.py": LINES, ".pythonrc.py": LINES}
        self.assertEqual(_run("ruff check app plugins scripts", files=files).reached, 1.0)


def _missed(exclude: str, files: dict[str, str], line: str = "ruff check .") -> list[str]:
    """What is said of `line` run in CI on a 30-line app/ and `files`, with `exclude` ruff's `extend-exclude`."""
    config = f"[project]\nname = 'app'\n[tool.ruff]\nextend-exclude = {exclude}\n"
    result = _run(line, files={"pyproject.toml": config, "app/__init__.py": LINES * 30, **files})
    return [str(detail) for detail in result.details]


class MissedPlaceTests(unittest.TestCase):
    """Missed code is named by the highest folder no run reaches any of; a file beside reached ones, by itself
    (upstream #750)."""

    def test_the_folder_named_is_the_one_that_holds_the_missed_code(self) -> None:
        """compiler-explorer: biome leaves out `lib/asm-docs/generated/`, not `lib/`."""
        files = {"app/deep/x.py": LINES * 5, "app/made/big.py": LINES * 50, "app/made/deep/more.py": LINES * 5}
        said = ["no run reaches app/made/ (55 lines, 61% of the Python lines)", "make its runs reach app/made/ too"]
        self.assertEqual(_missed('["app/made"]', files), said)

    def test_each_missed_folder_of_a_folder_partly_reached_is_named(self) -> None:
        files = {"app/a/x.py": LINES * 6, "app/b/y.py": LINES * 4}
        said = [
            "no run reaches app/a/ (6 lines, 15% of the Python lines)",
            "no run reaches app/b/ (4 lines, 10% of the Python lines)",
            "make its runs reach app/a/, app/b/ too",
        ]
        self.assertEqual(_missed('["app/a", "app/b"]', files), said)

    def test_a_file_beside_reached_ones_is_named_itself(self) -> None:
        files = {"app/deep/x.py": LINES * 5, "app/deep/y.py": LINES * 5, "top.py": LINES * 10}
        said = [
            "no run reaches app/deep/x.py (5 lines, 10% of the Python lines)",
            "no run reaches top.py (10 lines, 20% of the Python lines)",
            "make its runs reach app/deep/x.py, top.py too",
        ]
        self.assertEqual(_missed('["app/deep/x.py", "top.py"]', files), said)

    def test_a_folder_wholly_missed_is_named_not_the_folders_in_it(self) -> None:
        files = {"plugins/a/x.py": LINES * 5, "plugins/b/deep/y.py": LINES * 5}
        said = ["no run reaches plugins/ (10 lines, 25% of the Python lines)", "make its runs reach plugins/ too"]
        self.assertEqual(_missed('["plugins"]', files), said)

    def test_a_unit_no_run_reaches_is_named_by_its_top_folders_and_files(self) -> None:
        files = {"plugins/a/x.py": LINES * 10, "top.py": LINES * 10, "tests/test_app.py": LINES}
        said = [
            "no run reaches app/ (30 lines, 60% of the Python lines)",
            "no run reaches plugins/ (10 lines, 20% of the Python lines)",
            "no run reaches top.py (10 lines, 20% of the Python lines)",
            "make its runs reach app/, plugins/, top.py too",
        ]
        self.assertEqual(_missed("[]", files, "ruff check tests"), said)

    def test_a_place_in_another_unit_is_named_from_the_root(self) -> None:
        cli = {"tools/cli/pyproject.toml": "[project]\nname = 'cli'\n", "tools/cli/cli/main.py": LINES * 10}
        said = [
            "tools/cli: no run reaches tools/cli/cli/made/ (10 lines, 50% of the Python lines)",
            "tools/cli: make its runs reach tools/cli/cli/made/ too",
        ]
        self.assertEqual(_missed('["made"]', {**cli, "tools/cli/cli/made/x.py": LINES * 10}), said)

    def test_code_of_unknown_reach_is_named_apart_from_missed_code_which_fails(self) -> None:
        """mypy's settings exclude app/made/, whatever files it is given: the rest of app/ is not known."""
        files = {
            "app/__init__.py": LINES * 30,
            "app/made/x.py": LINES * 10,
            "mypy.ini": "[mypy]\nexclude = ^app/made/\n",
        }
        project = {"pyproject.toml": PYTHON["pyproject.toml"], **files}
        result = _run("mypy $FILES", files=project, check=type_checking)
        said = [str(detail) for detail in result.details]
        unread = "whether a run reaches app/__init__.py is not known (30 lines, 75% of the Python lines)"
        self.assertIn(unread, said)
        self.assertIn("no run reaches app/made/ (10 lines, 25% of the Python lines)", said)
        # Code no run reaches fails, whatever else is unknown (docs/rules.md section 1, rule 1).
        self.assertEqual(
            (result.status, result.message), (Status.FAIL, "mypy (mypy.ini) runs, but not on all the code")
        )
        # Allowed, the unknown counts as reached, and is still said.
        allowed = _run("mypy $FILES", files=project, check=type_checking, allow_unknown=True)
        self.assertIn(unread, [str(detail) for detail in allowed.details])

    def test_what_only_runs_after_merge_reach_of_a_folder_is_counted_without_what_no_run_reaches(self) -> None:
        files = {**PYTHON, "plugins/made/x.py": LINES * 40}
        late = {".github/workflows/main.yml": _workflow("ruff check app scripts plugins/extra.py", on=PUSH_TO_MAIN)}
        result = _run("ruff check app scripts", files={**files, **late})
        said = [str(detail) for detail in result.details]
        self.assertIn("no run reaches plugins/made/ (40 lines, 40% of the Python lines)", said)
        self.assertIn("only runs after merge reach plugins/ (10 lines, 10% of the Python lines)", said)
        self.assertIn("make its runs reach plugins/made/ too", said)


_CANNOT_FAIL = (
    "consider running pylint or flake8 in CI",
    "ruff check runs in CI but cannot fail it (|| true)",
    "remove `|| true` so that its failure fails CI",
)


class AdvisoryReachTests(unittest.TestCase):
    """A run that cannot fail CI is named for the code it reaches; the rest is out of reach (upstream #760)."""

    def test_code_a_run_that_cannot_fail_ci_misses_is_named(self) -> None:
        result = _run("ruff check app || true")
        self.assertEqual((result.status, result.message), (Status.FAIL, "ruff check cannot fail CI (|| true)"))
        missed = (
            "no run reaches plugins/ (10 lines, 17% of the Python lines)",
            "no run reaches scripts/ (20 lines, 33% of the Python lines)",
            "make its runs reach plugins/, scripts/ too",
        )
        self.assertEqual(tuple(map(str, result.details)), (*_CANNOT_FAIL, *missed))
        self.assertEqual((result.reached, result.floor), (1.0, 0.0))

    def test_a_run_that_reaches_all_the_code_says_nothing_of_reach(self) -> None:
        for line in ("ruff check . || true", "ruff check app plugins scripts || true"):
            with self.subTest(line=line):
                self.assertEqual(tuple(map(str, _run(line).details)), _CANNOT_FAIL)

    def test_a_run_that_reaches_none_of_a_language_s_code_is_said_to_run_on_none_of_it(self) -> None:
        """compiler-explorer's shape: biome is given `lib`, which holds no JavaScript."""
        files = {
            "package.json": '{"name": "app", "devDependencies": {"@biomejs/biome": "2"}}',
            "biome.json": "{}",
            "lib/app.ts": "export const a = 1;\n" * 10,
            "tools/build.js": "const b = 1;\n" * 10,
        }
        result = _run("npx biome check lib || true", files=files)
        message = "JavaScript: biome runs, but on none of this code; TypeScript: biome cannot fail CI (|| true)"
        self.assertEqual((result.status, result.message), (Status.FAIL, message))
        said = [str(detail) for detail in result.details]
        self.assertIn("JavaScript: no run reaches tools/ (10 lines, 100% of the JavaScript lines)", said)
        self.assertIn("JavaScript: make its runs reach tools/ too", said)
        self.assertIn("JavaScript and TypeScript: remove `|| true` so that its failure fails CI", said)
        self.assertEqual([line for line in said if "reach" in line and line.startswith("TypeScript")], [])

    def test_each_tool_is_named_once(self) -> None:
        files = {
            "package.json": '{"name": "app", "devDependencies": {"@biomejs/biome": "2", "eslint": "9"}}',
            "biome.json": "{}",
            "eslint.config.js": "export default [];\n",
            "lib/app.ts": "export const a = 1;\n" * 10,
            "tools/build.js": "const b = 1;\n" * 10,
        }
        for lines, tools in (
            (("npx biome check lib || true", "npx eslint lib || true"), "biome, eslint"),
            (("npx biome check lib || true", "npx biome check lib || echo failed"), "biome"),
        ):
            with self.subTest(lines=lines):
                message = _run(*lines, files=files).message
                self.assertTrue(message.startswith(f"JavaScript: {tools} runs, but on none of this code;"), message)

    def test_code_whose_reach_is_not_known_is_not_said_to_be_missed(self) -> None:
        self.assertEqual(tuple(map(str, _run("ruff check $FILES || true").details)), _CANNOT_FAIL)

    def test_a_run_only_after_merge_names_what_it_misses_once(self) -> None:
        late = {".github/workflows/main.yml": _workflow("ruff check app", on=PUSH_TO_MAIN)}
        result = _run(files={**PYTHON, **late})
        said = [str(detail) for detail in result.details]
        self.assertEqual(result.message, "ruff check runs only after merge, but not on all the code")
        self.assertEqual(said.count("no run reaches plugins/ (10 lines, 17% of the Python lines)"), 1, said)

    def test_only_the_runs_that_are_named_count(self) -> None:
        """A run that cannot fail CI beside one of the same tool that can is not named: it tells nothing of reach."""
        result = _run("ruff check app", "ruff check scripts || true")
        self.assertEqual(result.message, "ruff check runs, but not on all the code")
        self.assertEqual(
            [str(detail) for detail in result.details][-1], "make its runs reach plugins/, scripts/ too", result
        )

    def test_a_run_only_developers_make_of_a_tool_ci_runs_is_not_counted(self) -> None:
        """ruff format runs in CI, only to rewrite: its pre-commit hook is not named, and reaches nothing here."""
        hook = (
            "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.6.0\n    hooks:\n"
            "      - id: ruff-format\n        args: [--check]\n        files: ^plugins/\n"
        )
        files = {**PYTHON, ".pre-commit-config.yaml": hook}
        result = _run("ruff format app", "black --check scripts || true", files=files, check=code_formatting)
        self.assertEqual(result.message, "black cannot fail CI (|| true)")
        self.assertEqual([str(detail) for detail in result.details][-1], "make its runs reach app/, plugins/ too")

    def test_a_check_of_no_paths_says_nothing_of_reach(self) -> None:
        """What a test run names is what it runs, not the code it checks."""
        result = _run("pytest tests || true", check=tests_run)
        self.assertEqual(result.message, "pytest cannot fail CI (|| true)")
        self.assertEqual([detail for detail in map(str, result.details) if "reach" in detail], [], result)


def _configured(config: dict[str, str], line: str, check: Check = static_analysis) -> Result:
    """`line` run in CI on PYTHON, with the tools' `config` files."""
    return _run(line, files={**PYTHON, **config}, check=check)


class ExcludeTests(unittest.TestCase):
    """A tool's own settings scope its runs too (upstream #333); excluding non-product code takes nothing off."""

    def test_ruff_excludes_by_glob(self) -> None:
        for setting in ('exclude = ["plugins"]', 'extend-exclude = ["plugins/*"]', 'extend-exclude = ["extra.py"]'):
            with self.subTest(setting=setting):
                config = {"pyproject.toml": f"[project]\nname = 'app'\n[tool.ruff]\n{setting}\n"}
                result = _configured(config, "ruff check .")
                self.assertAlmostEqual(result.reached, 50 / 60, msg=result)
                self.assertIn("no run reaches plugins/ (10 lines, 17% of the Python lines)", result.details)

    def test_excluding_auxiliary_code_takes_nothing_off(self) -> None:
        config = {"ruff.toml": 'exclude = ["tests"]\n'}
        self.assertEqual(_configured(config, "ruff check .").reached, 1.0)

    def test_mypy_excludes_by_regular_expression_and_its_files_alone_are_checked(self) -> None:
        for pattern in ("^plugins/", "^plugins/.{1,99}$"):  # one expression, whatever commas it holds
            excluded = {"mypy.ini": f"[mypy]\nexclude = {pattern}\n"}
            self.assertAlmostEqual(_configured(excluded, "mypy .", type_checking).reached, 50 / 60)  # scripts/: product
        only = {"pyproject.toml": "[project]\nname = 'app'\n[tool.mypy]\nfiles = ['plugins']\n"}
        self.assertAlmostEqual(_configured(only, "mypy", type_checking).reached, 10 / 60)

    def test_pyright_and_pyrefly_include_and_exclude(self) -> None:
        """pallets/click's pyright `include = ["src", ...]` leaves its examples out."""
        for command, config in (
            ("pyright", "[tool.pyright]\ninclude = ['plugins']\n"),
            ("pyright", "[tool.pyright]\nexclude = ['plugins']\n"),
            ("pyrefly check", "[tool.pyrefly]\nproject-includes = ['plugins']\n"),
            ("pyrefly check", "[tool.pyrefly]\nproject-excludes = ['plugins']\n"),
        ):
            with self.subTest(config=config):
                share = _configured(
                    {"pyproject.toml": f"[project]\nname = 'app'\n{config}"}, command, type_checking
                ).reached
                self.assertAlmostEqual(share, 10 / 60 if "includes" in config or "include =" in config else 50 / 60)

    def test_coverage_measures_only_its_source(self) -> None:
        """celery/celery: `coverage run --source=celery` does not measure the examples unit's code."""
        report = "coverage report --fail-under=90"
        for config, line in (
            ({}, f"coverage run --branch --source=app,plugins -m pytest && {report}"),
            ({}, "pytest --cov=app --cov=plugins --cov-branch --cov-fail-under=90"),
            ({".coveragerc": "[run]\nbranch = true\nsource = app, plugins\n"}, f"coverage run -m pytest && {report}"),
            ({".coveragerc": "[run]\nbranch = true\nomit = scripts/*\n"}, f"coverage run -m pytest && {report}"),
        ):
            with self.subTest(config=config, line=line):
                result = _run(line, files={**PYTHON, **config}, check=coverage)
                self.assertEqual((result.status, result.reached), (Status.FAIL, 40 / 60), result)
        for line in (
            f"coverage run --branch -m pytest tests && {report}",
            "pytest tests --cov --cov-branch --cov-fail-under=90",
        ):
            with self.subTest(line=line):  # the tests a run selects are not what it measures
                self.assertEqual(_run(line, files=PYTHON, check=coverage).status, Status.PASS)

    def test_only_a_run_with_a_threshold_gates_the_code_it_measures(self) -> None:
        """A second job that measures everything with no threshold changes nothing (upstream #740)."""
        gated, plain = "pytest --cov=app --cov-branch --cov-fail-under=80", "pytest --cov --cov-branch"

        def run(workflows: dict[str, str]) -> Result:
            with temp_project({**PYTHON, **workflows, ".github/workflows/all.yml": _workflow(plain)}) as root:
                return coverage.run(make_context(root))

        before = run({GITHUB_WORKFLOW: _workflow(gated)})
        message = "branch coverage is gated with pytest-cov, but not on all the code"
        self.assertEqual((before.status, before.message, before.reached), (Status.FAIL, message, 30 / 60))
        self.assertIn("no run reaches scripts/ (20 lines, 33% of the Python lines)", before.details)
        # A threshold only after merge gates what its own run measures, too.
        late = run({".github/workflows/main.yml": _workflow(gated, on=PUSH_TO_MAIN)})
        self.assertEqual((late.status, late.message), (Status.FAIL, f"{LATE_COVERAGE}, but not on all the code"))
        self.assertAlmostEqual(late.fill, 0.5 * 30 / 60)

    def test_a_source_on_the_command_line_replaces_the_settings_one(self) -> None:
        files = {**PYTHON, ".coveragerc": "[run]\nbranch = true\nsource = app\n"}
        line = "pytest --cov=plugins --cov-branch --cov-fail-under=90"
        self.assertAlmostEqual(_run(line, files=files, check=coverage).reached, 10 / 60)

    def test_a_report_gates_what_the_runs_before_it_measured(self) -> None:
        """Upstream #763: `--source` replaces the settings' `source`, and the report holds only what was measured."""
        files = {**PYTHON, ".coveragerc": "[run]\nbranch = true\nsource = app\n"}
        line = "coverage run --source=plugins -m pytest && coverage report --fail-under=90"
        self.assertAlmostEqual(_run(line, files=files, check=coverage).reached, 10 / 60)
        # With no run before it, a report gates what its settings name.
        self.assertAlmostEqual(_run("coverage report --fail-under=90", files=files, check=coverage).reached, 0.5)
        # The report's own `--include` keeps to its paths.
        line = "coverage run --source=app,plugins -m pytest && coverage report --include=app/* --fail-under=90"
        self.assertAlmostEqual(_run(line, files=files, check=coverage).reached, 0.5)

    def test_a_coverage_source_names_a_package_by_its_dots(self) -> None:
        files = {**PYTHON, "app/core/model.py": LINES * 30, ".coveragerc": "[run]\nbranch = true\nsource = app.core\n"}
        result = _run("coverage run -m pytest && coverage report --fail-under=90", files=files, check=coverage)
        self.assertAlmostEqual(result.reached, 30 / 90, msg=result)

    def test_settings_that_leave_a_run_nothing_are_said_and_scope_only_their_tool_s_runs(self) -> None:
        config = {"ruff.toml": 'exclude = ["app", "plugins", "scripts", "tests"]\n'}
        why = "its settings leave it no file to check: ruff.toml exclude: app, plugins, scripts, tests"
        self.assertIn(f"ruff check runs in CI but checks nothing ({why})", _configured(config, "ruff check .").details)
        self.assertEqual(_configured(config, "mypy .", type_checking).status, Status.PASS)

    def test_what_coverage_after_merge_measures_counts_as_late(self) -> None:
        """What only a threshold after merge measures warns; what no run measures fails (upstream #739)."""

        def run(before: str, late: str) -> Result:
            """Coverage gated before merge on what `before` measures (if anything) and after it on `late`."""
            gate = "--cov-branch --cov-fail-under=90"
            files = {**PYTHON, ".github/workflows/main.yml": _workflow(f"pytest {late} {gate}", on=PUSH_TO_MAIN)}
            with temp_project(
                {**files, GITHUB_WORKFLOW: _workflow(f"pytest {before} {gate}")} if before else files
            ) as root:
                return coverage.run(make_context(root))

        partly = run("", "--cov=app")
        self.assertEqual((partly.status, partly.message), (Status.FAIL, f"{LATE_COVERAGE}, but not on all the code"))
        self.assertAlmostEqual(partly.fill, 0.5 * 30 / 60)
        rest = run("--cov=app --cov=plugins", "--cov=scripts")
        message = "branch coverage is gated with pytest-cov, but only after merge on scripts/"
        self.assertEqual((rest.status, rest.message, rest.causes), (Status.WARN, message, ("after-merge",)))
        # Code gated before merge fills its lines; code only runs after merge reach fills half of its own (#930).
        self.assertAlmostEqual(rest.fill, 40 / 60 + 0.5 * 20 / 60)
        self.assertIn("only runs after merge reach scripts/ (20 lines, 33% of the Python lines)", rest.details)
        some = run("--cov=app", "--cov=scripts")
        self.assertEqual(some.status, Status.FAIL)
        self.assertAlmostEqual(some.fill, 30 / 60 + 0.5 * 20 / 60)
        self.assertIn("no run reaches plugins/ (10 lines, 17% of the Python lines)", some.details)
        # The tests a run selects are not what it measures, after merge either.
        self.assertEqual(run("", "tests --cov").message, LATE_COVERAGE)

    def test_code_an_outside_generator_writes_may_be_excluded(self) -> None:
        """Output of outside generators (protoc, SWIG) may be excluded; the project's own generator's may not."""
        generated = {
            "app/api_pb2.py": "# Generated by the protocol buffer compiler.  DO NOT EDIT!\n" + LINES * 9,
            "ruff.toml": 'exclude = ["app/api_pb2.py"]\n',
        }
        self.assertEqual(_configured(generated, "ruff check .").reached, 1.0)
        own = {**generated, "app/api_pb2.py": "# Generated by tools/gen.py\n" + LINES * 9}
        self.assertLess(_configured(own, "ruff check .").reached, 1.0)

    def test_a_settings_file_in_a_folder_scopes_what_is_below_it(self) -> None:
        config = {"plugins/ruff.toml": 'exclude = ["extra.py", "__init__.py"]\n'}
        result = _configured(config, "ruff check .")
        self.assertAlmostEqual(result.reached, 50 / 60, msg=result)  # app/__init__.py is not below plugins/

    def test_a_name_alone_matches_anywhere_for_ruff_but_only_where_it_is_for_tsconfig(self) -> None:
        """ruff's bare `exclude` names match at any depth, paths only that one; tsconfig's `exclude` is anchored."""
        nested = {"app/plugins/deep.py": LINES * 10, "ruff.toml": 'exclude = ["plugins"]\n'}
        self.assertAlmostEqual(_configured(nested, "ruff check .").reached, 50 / 70)  # both plugins/ folders
        anchored = {**nested, "ruff.toml": 'exclude = ["app/plugins"]\n'}
        self.assertAlmostEqual(_configured(anchored, "ruff check .").reached, 60 / 70)  # only app/plugins/
        files = {
            "package.json": '{"name": "app", "main": "src/index.ts"}',
            "src/index.ts": "export const a = 1;\n" * 30,
            "src/types/estree.d.ts": "export type A = 1;\n" * 10,
            "types/vendor.d.ts": "export type B = 1;\n" * 10,
            "tsconfig.json": '{"exclude": ["types/"]}',
        }
        result = _run("npx tsc --noEmit", files=files, check=type_checking)
        self.assertEqual(result.reached, 0.8, result)

    def test_golangci_lints_exclusions_by_path(self) -> None:
        """golangci-lint's path exclusions, in every config version, are regular expressions of paths to drop."""
        files = {
            "go.mod": "module example.com/app\n\ngo 1.22\n",
            "main.go": "package main\n" + "var a = 1\n" * 29,
            "legacy/old.go": "package legacy\n" + "var b = 1\n" * 9,
        }
        for config in (
            "version: '2'\nlinters:\n  exclusions:\n    paths:\n      - legacy/\n",
            "issues:\n  exclude-dirs:\n    - ^legacy$\n",
            "issues:\n  exclude-files:\n    - old\\.go$\n",
            "run:\n  skip-dirs:\n    - legacy\n",
        ):
            with self.subTest(config=config):
                result = _run("golangci-lint run ./...", files={**files, ".golangci.yml": config})
                self.assertEqual(result.reached, 0.75, result)


JAVASCRIPT = {
    "package.json": '{"name": "app", "main": "src/index.js"}',
    "src/index.js": "export const a = 1;\n" * 30,
    "legacy/old.js": "export const b = 1;\n" * 10,
}


class ToolSettingsTests(unittest.TestCase):
    """ESLint's ignores and pre-commit's `files` and `exclude` scope their runs (upstream #333)."""

    def test_eslints_ignores(self) -> None:
        for config in (
            {".eslintignore": "# old code\nlegacy/\n"},
            {".eslintignore": "**/legacy\n!legacy/keep.js\n"},
            {".eslintrc.yml": "ignorePatterns:\n  - /legacy/\n"},
            {"package.json": '{"name": "app", "main": "src/index.js", "eslintConfig": {"ignorePatterns": "legacy"}}'},
            {".eslintrc.json": '{"ignorePatterns": ["legacy/**"], "rules": {}}'},
            {"eslint.config.js": 'export default [{ ignores: ["legacy/**"] }, { rules: {} }];\n'},
            {"eslint.config.mjs": 'export default defineConfig([globalIgnores(["legacy/"]), js.configs.base]);\n'},
        ):
            with self.subTest(config=config):
                result = _run("npx eslint .", files={**JAVASCRIPT, **config})
                self.assertEqual(result.reached, 0.75, result)

    def test_an_eslint_ignores_beside_other_keys_scopes_only_that_object(self) -> None:
        """`{ files: [...], ignores: [...] }` keeps only that object's rules off those files."""
        config = {"eslint.config.js": 'export default [{ files: ["**/*.js"], ignores: ["legacy/**"], rules: {} }];\n'}
        self.assertEqual(_run("npx eslint .", files={**JAVASCRIPT, **config}).reached, 1.0)

    def test_pre_commit_hooks_files_and_exclude(self) -> None:
        repo = "https://github.com/astral-sh/ruff-pre-commit"
        hook = f"repos:\n  - repo: {repo}\n    rev: v0.6.0\n    hooks:\n      - id: ruff\n"
        for config in (
            hook + "        exclude: ^plugins/\n",
            hook + "        files: ^(app|scripts|tests)/\n",
            "exclude: '^plugins/'\n" + hook,
            "files: ^(app|plugins|scripts)/\n" + hook + "        files: ^(app|scripts|tests)/\n",
        ):
            with self.subTest(config=config):
                result = _configured({".pre-commit-config.yaml": config}, "pre-commit run --all-files")
                self.assertAlmostEqual(result.reached, 50 / 60, msg=result)

    def test_an_eslintrc_that_does_not_parse_leaves_out_nothing(self) -> None:
        config = {".eslintrc.yml": "ignorePatterns: [legacy\n"}
        self.assertEqual(_run("npx eslint .", files={**JAVASCRIPT, **config}).reached, 1.0)


class DetectedTests(unittest.TestCase):
    """The Detected view shows which tools reach each folder of a language's product code (upstream #333)."""

    @staticmethod
    def _analysis(*steps: str, files: dict[str, str] | None = None) -> Analysis:
        with temp_project({**(files or PYTHON), **github_job("ubuntu-latest", *steps)}) as root:
            return analyse(make_context(root), ())

    def test_each_folder_names_the_tools_that_reach_it(self) -> None:
        analysis = self._analysis("ruff check .", "mypy app")
        self.assertIn(
            "  Reached: Python: app/ (30 lines): ruff check, mypy; scripts/ (20 lines): ruff check, not mypy; "
            "plugins/ (10 lines): ruff check, not mypy",
            text.detected_lines(analysis),
        )

    def test_a_tool_that_reaches_part_of_a_folder_or_what_is_not_known(self) -> None:
        files = {**PYTHON, "plugins/more.py": LINES * 5}
        analysis = self._analysis("mypy plugins/extra.py", "ruff check $CHANGED", files=files)
        self.assertIn(
            "  Reached: Python: app/ (30 lines): ruff check (not known), not mypy; "
            "scripts/ (20 lines): ruff check (not known), not mypy; "
            "plugins/ (15 lines): mypy (part), ruff check (not known)",
            text.detected_lines(analysis),
        )

    def test_a_language_no_tool_runs_on_is_not_listed(self) -> None:
        self.assertFalse([line for line in text.detected_lines(self._analysis("echo hi")) if "Reached" in line])

    def test_every_view_shows_it(self) -> None:
        analysis = self._analysis("ruff check app")
        self.assertIn("plugins/ (10 lines): not ruff check", html.render(analysis))
        self.assertIn("plugins/ (10 lines): not ruff check", tui.detected(analysis))
