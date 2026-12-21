from __future__ import annotations

import os
import shutil
import unittest
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from project_validator.analysis import analyse
from project_validator.checks.ci_current import BADGE_HINT, HISTORY_NOTE, REMOVE_HINT, ci_current
from project_validator.checks.platform_matrix import platform_matrix
from project_validator.checks.static_analysis import static_analysis
from project_validator.core import Detail, Options, Result, Status
from project_validator.facts import CiConfiguration, CiJob, Command
from project_validator.plugins import discover
from project_validator.views import text
from tests.support import make_context, project_facts, temp_project
from tests.test_project import git

WORKFLOW = {
    ".github/workflows/ci.yml": "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
}
TRAVIS = {".travis.yml": "language: cpp\nscript: make\n"}
# Another CI the repository's host runs by default, so it needs no evidence that it runs.
GITLAB = {".gitlab-ci.yml": "test:\n  script: make\n"}
APPVEYOR = {"appveyor.yml": "build_script:\n  - make\n"}
APPVEYOR_BADGE = "[![Build](https://ci.appveyor.com/api/projects/status/abc)](https://ci.appveyor.com/project/o/r)\n"
ORG_BADGE = "[![Build Status](https://travis-ci.org/o/r.png?branch=master)](https://travis-ci.org/o/r)\n"
COM_BADGE = "[![Build Status](https://app.travis-ci.com/o/r.svg?branch=master)](https://app.travis-ci.com/o/r)\n"


def _run(files: Mapping[str, str], options: Options | None = None) -> Result:
    with temp_project(files) as root:
        return ci_current.run(make_context(root, options))


def _commit(root: Path, paths: list[str], date: str) -> None:
    """Commit `paths` as of `date` (ISO 8601)."""
    git(root, "add", *paths)
    environment = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    previous = {name: os.environ.get(name) for name in environment}
    os.environ.update(environment)
    try:
        git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", date)
    finally:
        for name, value in previous.items():
            if value is None:
                del os.environ[name]
            else:
                os.environ[name] = value


def _date(path: Path, date: str) -> None:
    """Set the file's modification time to `date` (ISO 8601)."""
    seconds = datetime.fromisoformat(date).timestamp()
    os.utime(path, (seconds, seconds))


def _run_with_history(files: Mapping[str, str], commits: list[tuple[list[str], str]]) -> Result:
    """Run on a git checkout of `files`, each group of paths committed as of its date, in order."""
    with temp_project(files) as root:
        git(root, "init", "-q")
        for paths, date in commits:
            _commit(root, paths, date)
        return ci_current.run(make_context(root))


class CiCurrentTests(unittest.TestCase):
    def test_applies_to_every_language(self) -> None:
        self.assertEqual(ci_current.languages, frozenset())

    def test_is_skipped_without_ci(self) -> None:
        self.assertEqual(_run({"README.md": "# app\n"}), Result.skipped("no CI configuration"))

    def test_ci_without_git_history_passes_and_says_its_age_was_not_compared(self) -> None:
        self.assertEqual(
            _run({**WORKFLOW, **GITLAB}), Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE)
        )

    def test_one_provider_has_no_other_to_be_compared_with(self) -> None:
        """Ages are compared between providers, so one provider needs no dates."""
        for spread in (False, True):
            with (
                self.subTest(spread=spread),
                temp_project({**WORKFLOW, ".github/workflows/old.yml": "on: push\n"}) as root,
            ):
                if spread:
                    _date(root / ".github/workflows/old.yml", "2015-01-01T00:00:00Z")
                result = ci_current.run(make_context(root))
            self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_without_git_history_the_file_dates_tell_when_each_configuration_changed(self) -> None:
        """Without history, a file is dated by its last write, never before its last commit."""
        with temp_project({**WORKFLOW, **TRAVIS}) as root:
            _date(root / ".travis.yml", "2018-10-20T14:50:08Z")
            _date(root / ".github/workflows/ci.yml", "2026-04-14T17:49:00Z")
            result = ci_current.run(make_context(root))
        self.assertEqual(
            result,
            replace(
                Result.warned(
                    "Travis CI is not shown to run here, so it can break unnoticed",
                    ".travis.yml: last modified 2018-10-20 (its file date), 7 years before GitHub Actions (2026-04-14)",
                    REMOVE_HINT,
                    cause="found",
                ),
                floor=0.5,
            ),
        )

    def test_several_configurations_left_behind_are_named_together(self) -> None:
        with temp_project({**WORKFLOW, **TRAVIS, **GITLAB}) as root:
            _date(root / ".travis.yml", "2018-10-20T14:50:08Z")
            _date(root / ".gitlab-ci.yml", "2019-10-20T14:50:08Z")
            _date(root / ".github/workflows/ci.yml", "2026-04-14T17:49:00Z")
            result = ci_current.run(make_context(root))
        self.assertEqual(
            (result.status, result.message, result.floor),
            (Status.WARN, "GitLab CI and Travis CI are not shown to run here, so they can break unnoticed", 1 / 3),
        )

    def test_file_dates_within_a_day_of_each_other_are_a_fresh_checkout_and_tell_nothing(self) -> None:
        with temp_project({**WORKFLOW, **GITLAB}) as root:
            _date(root / ".gitlab-ci.yml", "2026-04-14T00:00:00Z")
            _date(root / ".github/workflows/ci.yml", "2026-04-14T20:00:00Z")
            result = ci_current.run(make_context(root))
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))

    def test_a_travis_configuration_whose_badges_are_of_travis_ci_org_is_defunct(self) -> None:
        """travis-ci.org shut down in June 2021: a README still showing its badge means Travis CI has not run since."""
        self.assertEqual(
            _run({**WORKFLOW, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}"}),
            replace(
                Result.failed(
                    "1 CI configuration is defunct: Travis CI",
                    ".travis.yml: README.md's Travis CI badge is of travis-ci.org, which shut down in June 2021",
                    REMOVE_HINT,
                    HISTORY_NOTE,
                ),
                floor=0.5,  # 1 of its 2 configurations is in use (#933)
            ),
        )

    def test_the_readme_judged_is_the_one_the_badges_row_reads(self) -> None:
        """Only the root README counts, not a docs page with an old badge; the reason is given once."""
        files = {**WORKFLOW, **TRAVIS, "README.md": f"# app\n{COM_BADGE}", "docs/README.md": f"# docs\n{ORG_BADGE}"}
        self.assertEqual(_run(files), Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))

    def test_a_readme_in_markdown_by_another_suffix_is_read(self) -> None:
        """Regression: gron's README.mkd (upstream #488)."""
        badge = "[![Build Status](https://travis-ci.org/tomnomnom/gron.svg?branch=master)](https://travis-ci.org/tomnomnom/gron)\n"
        result = _run({**WORKFLOW, **TRAVIS, "README.mkd": f"# gron\n{badge}"})
        self.assertEqual(result.message, "1 CI configuration is defunct: Travis CI")

    def test_a_travis_ci_com_badge_shows_the_project_moved(self) -> None:
        result = _run({**WORKFLOW, **TRAVIS, "README.md": f"# app\n{COM_BADGE}"})
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))


LGTM = {".lgtm.yml": "extraction:\n  cpp:\n    index:\n      build_command: make\n"}
LGTM_BADGE = "[![Alerts](https://img.shields.io/lgtm/alerts/g/o/r.svg)](https://lgtm.com/projects/g/o/r/alerts/)\n"
LGTM_FILE = ".lgtm.yml: LGTM.com shut down in December 2022"
LGTM_SHOWN = "README.md: a badge of LGTM.com, which shut down in December 2022"


class ShutDownServiceTests(unittest.TestCase):
    """#716: a configuration file or README badge of a service that shut down is defunct, whatever else runs."""

    def test_a_configuration_file_of_one_is_defunct(self) -> None:
        self.assertEqual(
            _run({**WORKFLOW, **LGTM}),
            replace(Result.failed("1 CI configuration is defunct: LGTM.com", LGTM_FILE, REMOVE_HINT), floor=0.5),
        )

    def test_its_other_file_name_and_its_badge_are_named(self) -> None:
        files = {**WORKFLOW, "lgtm.yml": LGTM[".lgtm.yml"], "README.md": f"# app\n{LGTM_BADGE}"}
        self.assertEqual(
            _run(files),
            replace(
                Result.failed(
                    "1 CI configuration is defunct: LGTM.com",
                    "lgtm.yml: LGTM.com shut down in December 2022",
                    LGTM_SHOWN,
                    REMOVE_HINT,
                ),
                floor=0.5,
            ),
        )

    def test_a_badge_alone_is_defunct(self) -> None:
        for badge in (LGTM_BADGE, "![Grade](https://img.shields.io/lgtm/grade/cpp/g/o/r.svg)\n"):
            with self.subTest(badge=badge):
                self.assertEqual(
                    _run({**WORKFLOW, "README.md": f"# app\n{badge}"}),
                    replace(
                        Result.failed(
                            "1 README badge is of a service that shut down: LGTM.com", LGTM_SHOWN, BADGE_HINT
                        ),
                        floor=0.5,  # the badge's service beside the one configuration in use
                    ),
                )

    def test_it_fails_without_any_ci_too(self) -> None:
        self.assertEqual(_run(LGTM).status, Status.FAIL)
        self.assertEqual(_run({"README.md": LGTM_BADGE}).status, Status.FAIL)

    def test_a_travis_ci_org_badge_beside_a_live_one_leaves_the_configuration_live(self) -> None:
        """The travis-ci.com badge shows the project moved; the other badge still shows nothing."""
        result = _run({**WORKFLOW, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}{COM_BADGE}"})
        self.assertEqual(
            result,
            replace(
                Result.failed(
                    "1 README badge is of a service that shut down: travis-ci.org",
                    "README.md: a badge of travis-ci.org, which shut down in June 2021",
                    BADGE_HINT,
                    HISTORY_NOTE,
                ),
                floor=2 / 3,
            ),
        )

    def test_a_travis_ci_org_badge_with_no_travis_configuration_is_a_dead_badge(self) -> None:
        result = _run({**WORKFLOW, "README.md": f"# app\n{ORG_BADGE}"})
        self.assertEqual(result.message, "1 README badge is of a service that shut down: travis-ci.org")

    def test_a_defunct_configuration_and_a_dead_badge_are_both_said(self) -> None:
        result = _run({**WORKFLOW, **LGTM, "README.md": f"# app\n{ORG_BADGE}"})
        said = "1 CI configuration is defunct: LGTM.com; 1 README badge is of a service that shut down: travis-ci.org"
        self.assertEqual(
            result,
            replace(
                Result.failed(
                    said,
                    LGTM_FILE,
                    "README.md: a badge of travis-ci.org, which shut down in June 2021",
                    REMOVE_HINT,
                    BADGE_HINT,
                ),
                floor=1 / 3,
            ),
        )

    def test_several_of_each_are_counted(self) -> None:
        both_badges = f"# app\n{ORG_BADGE}{LGTM_BADGE}"
        for files, said in (
            (
                {**WORKFLOW, **TRAVIS, **LGTM, "README.md": f"# app\n{ORG_BADGE}"},
                "2 CI configurations are defunct: Travis CI, LGTM.com",
            ),
            (
                {**WORKFLOW, "README.md": both_badges},
                "2 README badges are of services that shut down: LGTM.com, travis-ci.org",
            ),
        ):
            with self.subTest(said=said):
                self.assertEqual(_run(files).message, said)

    def test_each_reason_is_about_the_file_or_the_readme_it_names(self) -> None:
        files = {**WORKFLOW, **TRAVIS, **LGTM, "README.md": f"# app\n{ORG_BADGE}{LGTM_BADGE}"}
        details = [detail for detail in _run(files).details if isinstance(detail, Detail)]
        self.assertEqual(
            [(str(detail), detail.file) for detail in details],
            [
                (
                    ".travis.yml: README.md's Travis CI badge is of travis-ci.org, which shut down in June 2021",
                    ".travis.yml",
                ),
                (LGTM_FILE, ".lgtm.yml"),
                (LGTM_SHOWN, "README.md"),
            ],
        )

    def test_a_file_of_that_name_below_the_root_is_not_the_service_s(self) -> None:
        self.assertEqual(_run({**WORKFLOW, "docs/.lgtm.yml": LGTM[".lgtm.yml"]}).status, Status.PASS)

    def test_the_map_lists_the_file_as_defunct_ci_and_no_badge(self) -> None:
        with temp_project({**WORKFLOW, **LGTM, "README.md": f"# app\n{ORG_BADGE}"}) as root:
            self.assertEqual(make_context(root).structure.ci_defunct, ("LGTM.com (.lgtm.yml)",))


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class HistoryTests(unittest.TestCase):
    def test_a_ci_configuration_left_years_behind_another_is_not_shown_to_run(self) -> None:
        result = _run_with_history(
            {**WORKFLOW, **TRAVIS}, [([".travis.yml"], "2018-10-20T14:50:08Z"), ([".github"], "2026-04-14T17:49:00Z")]
        )
        self.assertEqual(
            result,
            replace(
                Result.warned(
                    "Travis CI is not shown to run here, so it can break unnoticed",
                    ".travis.yml: last changed 2018-10-20, 7 years before GitHub Actions (2026-04-14)",
                    REMOVE_HINT,
                    cause="found",
                ),
                floor=0.5,
            ),
        )

    def test_the_newest_file_of_a_provider_is_when_it_last_changed(self) -> None:
        workflows = {**WORKFLOW, ".github/workflows/old.yml": WORKFLOW[".github/workflows/ci.yml"]}
        result = _run_with_history(
            {**workflows, **TRAVIS},
            [
                ([".github/workflows/old.yml"], "2015-01-01T00:00:00Z"),
                ([".travis.yml"], "2024-01-01T00:00:00Z"),
                ([".github/workflows/ci.yml"], "2025-06-01T00:00:00Z"),
            ],
        )
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_two_years_apart_or_less_is_current(self) -> None:
        result = _run_with_history(
            {**WORKFLOW, **TRAVIS}, [([".travis.yml"], "2024-05-01T00:00:00Z"), ([".github"], "2026-04-30T00:00:00Z")]
        )
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_a_lone_ci_configuration_is_never_unused_by_age(self) -> None:
        result = _run_with_history(GITLAB, [([".gitlab-ci.yml"], "2012-01-01T00:00:00Z")])
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_certain_evidence_fails_even_when_the_history_also_shows_it(self) -> None:
        result = _run_with_history(
            {**WORKFLOW, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}"},
            [([".travis.yml", "README.md"], "2018-10-20T00:00:00Z"), ([".github"], "2026-04-14T00:00:00Z")],
        )
        self.assertEqual(
            result,
            replace(
                Result.failed(
                    "1 CI configuration is defunct: Travis CI",
                    ".travis.yml: README.md's Travis CI badge is of travis-ci.org, which shut down in June 2021",
                    ".travis.yml: last changed 2018-10-20, 7 years before GitHub Actions (2026-04-14)",
                    REMOVE_HINT,
                ),
                floor=0.5,
            ),
        )

    def test_a_shallow_clone_has_no_history_to_compare(self) -> None:
        with temp_project({**WORKFLOW, **GITLAB}) as source:
            git(source, "init", "-q")
            _commit(source, [".gitlab-ci.yml"], "2018-01-01T00:00:00Z")
            _commit(source, [".github"], "2026-01-01T00:00:00Z")
            with temp_project({}) as parent:
                clone = parent / "clone"
                git(parent, "clone", "-q", "--depth", "1", f"file://{source}", str(clone))
                result = ci_current.run(make_context(clone))
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))


class LeftOutTests(unittest.TestCase):
    """A defunct configuration counts against the project once, here; what CI is judged to do is what live CI does."""

    def test_a_defunct_configuration_leaves_no_facts(self) -> None:
        with temp_project({**WORKFLOW, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}"}) as root:
            context = make_context(root)
            self.assertEqual([found.path for found in context.live_ci_files], [".github/workflows/ci.yml"])
            ci = (*context.facts.of(CiConfiguration), *context.facts.of(CiJob), *context.facts.of(Command))
            self.assertEqual([fact for fact in ci if fact.origin.path == ".travis.yml"], [])

    def test_a_defunct_configuration_read_only_heuristically_makes_nothing_unknown(self) -> None:
        """Regression: ChaiScript's defunct .travis.yml, scanned heuristically, made every CI question unknown."""
        readable = {".github/workflows/ci.yml": WORKFLOW[".github/workflows/ci.yml"].replace("make", "echo build")}
        files = {**readable, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}", "main.cpp": "int main() {}\n"}
        with temp_project(files) as root:
            result = static_analysis.run(make_context(root))
        self.assertNotEqual(result.status, Status.UNKNOWN)
        self.assertFalse([detail for detail in result.details if ".travis.yml" in detail])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_configuration_left_years_behind_is_left_out_too(self) -> None:
        with temp_project({**WORKFLOW, **TRAVIS}) as root:
            git(root, "init", "-q")
            _commit(root, [".travis.yml"], "2018-10-20T14:50:08Z")
            _commit(root, [".github"], "2026-04-14T17:49:00Z")
            context = make_context(root)
            self.assertEqual([found.path for found in context.live_ci_files], [".github/workflows/ci.yml"])

    def test_the_summary_says_what_was_left_out(self) -> None:
        with temp_project({**WORKFLOW, **TRAVIS, "README.md": f"# app\n{ORG_BADGE}"}) as root:
            report = text.render(analyse(make_context(root), discover().checks))
        self.assertIn("  CI: GitHub Actions: 1 job in 1 file; left out as defunct: Travis CI (.travis.yml)", report)


# cxxopts's .travis.yml (upstream #488), cut to two jobs.
CXXOPTS_TRAVIS = """sudo: required
dist: trusty
language: cpp
os:
  - linux
matrix:
  include:
    - os: linux
      env: COMPILER=g++-6
    - os: linux
      env: COMPILER=g++-7
script: >
  cmake -DCMAKE_CXX_COMPILER=$COMPILER .. && make && make test
"""
# woo's .travis.yml (fukamachi/woo), cut to the keys that make its jobs.
WOO_TRAVIS = """language: common-lisp
sudo: required

os:
  - linux
  - osx

env:
  matrix:
    - LISP=sbcl

script:
  - ros -s woo-test
  - rove woo-test.asd
"""
# SnapKit's .travis.yml (SnapKit/SnapKit): its only CI.
SNAPKIT_TRAVIS = """language: objective-c
osx_image: xcode11

env:
  - ACTION=test  PLATFORM=Mac     DESTINATION='platform=macOS'

script:
  - set -o pipefail && xcodebuild -scheme SnapKit -destination "$DESTINATION" $ACTION | xcpretty
"""
DIST_REASON = ".travis.yml: dist: trusty is a build environment Travis CI has discontinued"
OSX_REASON = ".travis.yml: os: osx: Travis CI stopped running macOS jobs on March 31st, 2025"
UNSETTLED = (
    ".travis.yml: no README badge or history shows that Travis CI runs it: "
    "travis-ci.org shut down in June 2021, and travis-ci.com builds open-source projects only on credits"
)


class RetiredImageTests(unittest.TestCase):
    """A shallow checkout has no history: the configuration's own build environments say it can't run (#488)."""

    def test_a_dist_travis_has_discontinued_is_defunct(self) -> None:
        self.assertEqual(
            _run({**WORKFLOW, ".travis.yml": CXXOPTS_TRAVIS}),
            replace(
                Result.failed("1 CI configuration is defunct: Travis CI", DIST_REASON, REMOVE_HINT, HISTORY_NOTE),
                floor=0.5,
            ),
        )

    def test_a_dist_of_one_included_job_is_enough(self) -> None:
        travis = "language: cpp\nscript: make\njobs:\n  include:\n    - dist: focal\n    - dist: xenial\n"
        result = _run({**WORKFLOW, ".travis.yml": travis})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn(".travis.yml: dist: xenial is a build environment Travis CI has discontinued", result.details)

    def test_macos_jobs_no_longer_run(self) -> None:
        self.assertEqual(
            _run({**WORKFLOW, ".travis.yml": WOO_TRAVIS}),
            replace(
                Result.failed("1 CI configuration is defunct: Travis CI", OSX_REASON, REMOVE_HINT, HISTORY_NOTE),
                floor=0.5,
            ),
        )

    def test_an_osx_image_is_a_macos_job(self) -> None:
        self.assertEqual(
            _run({".travis.yml": SNAPKIT_TRAVIS}),
            Result.failed(
                "1 CI configuration is defunct: Travis CI",
                ".travis.yml: osx_image: xcode11: Travis CI stopped running macOS jobs on March 31st, 2025",
                REMOVE_HINT,
            ),
        )

    def test_an_excluded_macos_job_is_no_job(self) -> None:
        travis = "language: c\nscript: make\nos:\n  - linux\n  - osx\njobs:\n  exclude:\n    - os: osx\n"
        result = _run({**WORKFLOW, ".travis.yml": travis, "README.md": f"# app\n{COM_BADGE}"})
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))

    def test_a_current_dist_is_no_evidence_either_way(self) -> None:
        travis = "language: cpp\ndist: jammy\nscript: make\n"
        self.assertEqual(_run({**WORKFLOW, ".travis.yml": travis}).status, Status.UNKNOWN)


class UnsettledTests(unittest.TestCase):
    """Travis CI no longer builds open source free: whether it runs is unknown unless something settles it (#488)."""

    def test_a_travis_configuration_nothing_settles_is_unknown(self) -> None:
        result = _run({**WORKFLOW, **TRAVIS})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertEqual(result.message, "whether Travis CI runs is unknown: nothing in the repository shows it")
        self.assertIn(UNSETTLED, result.details)
        self.assertEqual(result.details[-1], "pass --allow-unknown to judge only what could be read")

    def test_a_lone_travis_configuration_is_unknown_too(self) -> None:
        self.assertEqual(_run(TRAVIS).status, Status.UNKNOWN)

    def test_history_settles_it_only_beside_another_configuration_s(self) -> None:
        """A file is kept current beside another's when both have a history: one committed alone shows nothing."""
        when = "2024-05-01T12:00:00Z"
        alone = _run_with_history({**WORKFLOW, **TRAVIS}, [([".travis.yml"], when)])
        self.assertEqual(alone.status, Status.UNKNOWN)
        self.assertIn(UNSETTLED, alone.details)
        others = _run_with_history({**WORKFLOW, **GITLAB, **TRAVIS}, [([".github", ".gitlab-ci.yml"], when)])
        self.assertEqual(others.status, Status.UNKNOWN)
        self.assertIn(UNSETTLED, others.details)
        beside = _run_with_history({**WORKFLOW, **TRAVIS}, [([".github", ".travis.yml"], when)])
        self.assertEqual(beside, Result.passed("no CI configuration is known to be defunct"))

    def test_allow_unknown_takes_it_as_live_and_says_so(self) -> None:
        self.assertEqual(
            _run({**WORKFLOW, **TRAVIS}, Options(allow_unknown=True)),
            Result.passed("no CI configuration is known to be defunct", UNSETTLED, HISTORY_NOTE),
        )

    def test_a_travis_ci_com_badge_settles_it(self) -> None:
        result = _run({**TRAVIS, "README.md": f"# app\n{COM_BADGE}"})
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_the_ledger_books_it_on_its_own(self) -> None:
        self.assertEqual(_run({**WORKFLOW, **TRAVIS}).causes, ("unproven",))


class EvidenceTests(unittest.TestCase):
    """Ground-truth rule 16: every CI needing setup outside the repository is shown to run, like Travis CI; one its
    host runs by default is assumed to (mirrors run it too, so the git remote decides nothing)."""

    def test_a_ci_needing_setup_with_no_badge_or_history_errs(self) -> None:
        result = _run({**WORKFLOW, **APPVEYOR})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertEqual(result.message, "whether AppVeyor runs is unknown: nothing in the repository shows it")
        self.assertIn(
            "appveyor.yml: no README badge or history shows that AppVeyor runs it: AppVeyor builds a repository only "
            "once a project is added for it on appveyor.com",
            result.details,
        )

    def test_its_status_badge_shows_it_runs(self) -> None:
        result = _run({**WORKFLOW, **APPVEYOR, "README.md": f"# app\n{APPVEYOR_BADGE}"})
        self.assertEqual(result, Result.passed("no CI configuration is known to be defunct", HISTORY_NOTE))

    def test_ci_the_host_runs_by_default_needs_no_evidence(self) -> None:
        self.assertEqual(_run(GITLAB), Result.passed("no CI configuration is known to be defunct"))
        self.assertEqual(_run(WORKFLOW), Result.passed("no CI configuration is known to be defunct"))

    def test_a_link_to_the_site_read_the_docs_builds_shows_it_runs(self) -> None:
        rtd = {".readthedocs.yaml": "version: 2\n"}
        for link in ("https://rich.readthedocs.io/en/latest/", "https://docs.celeryq.dev/en/stable/intro.html"):
            with self.subTest(link=link):
                result = _run({**WORKFLOW, **rtd, "README.md": f"# app\nDocs: {link}\n"})
                self.assertEqual(result.status, Status.PASS)
        self.assertEqual(_run({**WORKFLOW, **rtd, "README.md": "# app\n"}).status, Status.UNKNOWN)

    def test_a_jenkinsfile_needs_evidence_too(self) -> None:
        result = _run({**WORKFLOW, "Jenkinsfile": "pipeline { stages { stage('t') { steps { sh 'make' } } } }\n"})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("Jenkins", result.message)

    def test_kokoro_needs_evidence_too(self) -> None:
        """grpc-go: Kokoro jobs are `.cfg` files naming a script, anywhere; Google sets the jobs up on its side."""
        job = {"test/kokoro/xds.cfg": 'build_file: "grpc-go/test/kokoro/xds.sh"\ntimeout_mins: 360\n'}
        result = _run({**WORKFLOW, **job})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("Kokoro", result.message)

    def test_a_kokoro_job_runs_the_script_it_names(self) -> None:
        """grpc-go: `build_file` names the script under the checkout's repository directory."""
        files = {
            "test/kokoro/xds.cfg": 'build_file: "grpc-go/test/kokoro/xds.sh"\n',
            "test/kokoro/xds.sh": "#!/bin/bash\nset -euo pipefail\ngo test ./...\n",
        }
        self.assertIn(("go", "test", "./..."), {fact.argv for fact in project_facts(files).of(Command)})

    def test_a_kokoro_build_file_without_its_repository_directory_names_no_job(self) -> None:
        facts = project_facts({"kokoro/xds.cfg": 'build_file: "xds.sh"\n', "xds.sh": "go test ./...\n"})
        self.assertEqual((facts.of(CiJob), facts.of(Command)), ((), ()))

    def test_pre_commit_ci_needs_its_badge_not_its_configuration(self) -> None:
        """Its `ci:` section is configuration, like `.travis.yml`; only a badge or history shows the app runs it."""
        hooks = {".pre-commit-config.yaml": "ci:\n  autofix_prs: false\nrepos: []\n"}
        result = _run({**WORKFLOW, **hooks})
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertIn("pre-commit.ci", result.message)
        badge = "[![pre-commit.ci](https://results.pre-commit.ci/badge/github/o/r/main.svg)](https://results.pre-commit.ci)\n"
        self.assertEqual(_run({**WORKFLOW, **hooks, "README.md": f"# app\n{badge}"}).status, Status.PASS)

    def test_it_is_still_judged_as_live(self) -> None:
        """Only ci-current errs: what the configuration runs still counts everywhere else."""
        with temp_project({**WORKFLOW, **APPVEYOR}) as root:
            context = make_context(root)
            self.assertIn("appveyor.yml", [found.path for found in context.live_ci_files])


class DecentCiTests(unittest.TestCase):
    """decent_ci (upstream #719): a self-hosted CI known by its files at the root, set up outside the repository."""

    CONFIGURATION = "compilers:\n  - name: gcc\n    version: 4.8\n"
    SETUP = "decent_ci builds a repository only on a machine set up for it outside the repository"

    def test_each_of_its_file_names_needs_evidence_that_it_runs(self) -> None:
        # Its own names (lib/configuration.rb): the shared file, then one per OS, OS release or distribution.
        for path in (
            ".decent_ci.yaml",
            ".decent_ci-Linux.yaml",
            ".decent_ci-MacOS.yaml",
            ".decent_ci-Windows-10.yaml",
            ".decent_ci-Linux-Ubuntu.yaml",
        ):
            with self.subTest(path=path):
                result = _run({**WORKFLOW, path: self.CONFIGURATION})
                self.assertEqual(result.status, Status.UNKNOWN)
                self.assertEqual(
                    result.message, "whether decent_ci runs is unknown: nothing in the repository shows it"
                )
                self.assertIn(
                    f"{path}: no README badge or history shows that decent_ci runs it: {self.SETUP}", result.details
                )

    def test_a_file_it_does_not_read_is_none_of_its_configuration(self) -> None:
        for path in (
            "ci/.decent_ci.yaml",
            ".decent_ci.yml",
            ".decent_ci_notes.yaml",
            "decent_ci.yaml",
            ".decent_ci.yaml.bak",
            ".decent_ci-Linux-Ubuntu-22.yaml",
        ):
            with self.subTest(path=path):
                result = _run({**WORKFLOW, path: self.CONFIGURATION})
                self.assertEqual(result, Result.passed("no CI configuration is known to be defunct"))

    def test_its_files_left_years_behind_another_ci_are_not_shown_to_run(self) -> None:
        # ChaiScript: four files last changed between 2014 and 2016, beside workflows of 2026.
        files = {**WORKFLOW, ".decent_ci.yaml": self.CONFIGURATION, ".decent_ci-Linux.yaml": self.CONFIGURATION}
        result = _run_with_history(
            files,
            [
                ([".decent_ci.yaml"], "2014-08-02T10:00:00Z"),
                ([".decent_ci-Linux.yaml"], "2016-03-05T10:00:00Z"),
                ([".github"], "2026-04-14T17:49:00Z"),
            ],
        )
        self.assertEqual(
            result,
            replace(
                Result.warned(
                    "decent_ci is not shown to run here, so it can break unnoticed",
                    ".decent_ci-Linux.yaml: last changed 2016-03-05, 10 years before GitHub Actions (2026-04-14)",
                    REMOVE_HINT,
                    cause="found",
                ),
                floor=0.5,
            ),
        )


class DefunctPlatformTests(unittest.TestCase):
    def test_a_macos_job_only_a_defunct_travis_configuration_has_is_no_macos(self) -> None:
        """Regression: platform-matrix credited woo's defunct osx job as macOS."""
        files = {**WORKFLOW, ".travis.yml": WOO_TRAVIS, "woo.asd": "(defsystem woo)\n", "src/woo.lisp": "(+ 1 2)\n"}
        with temp_project(files) as root:
            result = platform_matrix.run(make_context(root))
        self.assertNotIn("macos", " ".join((result.message, *result.details)).lower())


if __name__ == "__main__":
    unittest.main()
