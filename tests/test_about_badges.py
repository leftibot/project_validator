"""The README's badges, shown in "About the project" without a status (#933): no longer a check, they stay evidence
that CI runs (docs/rules.md section 6)."""

from __future__ import annotations

import shutil
import unittest
from collections.abc import Mapping
from pathlib import Path

from project_validator.about.badges import badges
from tests.support import FIXTURES, make_context, temp_project
from tests.test_project import git

CI_BADGE = "![ci](https://github.com/o/r/actions/workflows/ci.yml/badge.svg)"
QUALITY_BADGE = "![codecov](https://codecov.io/gh/o/r/graph/badge.svg)"
# A quality badge of a service reading the repository, which needs no upload in CI (#723).
SERVICE_BADGE = "![sonar](https://sonarcloud.io/api/project_badges/measure?project=r&metric=alert_status)"


# A job uploading to the coverage services, whose badges then show its code (#723).
BARE = {
    ".github/workflows/ci.yml": "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: make\n"
}
WORKFLOW = {
    ".github/workflows/ci.yml": BARE[".github/workflows/ci.yml"]
    + "      - run: codecov upload-process\n      - run: coveralls report\n"
}
# The configuration of each CI provider whose configuration lives in the repository.
CONFIGURATIONS = {
    "GitLab CI": ".gitlab-ci.yml",
    "CircleCI": ".circleci/config.yml",
    "Travis CI": ".travis.yml",
    "Drone": ".drone.yml",
    "Cirrus CI": ".cirrus.yml",
    "Woodpecker": ".woodpecker.yml",
}


def _shown(root: Path) -> tuple[str, str] | None:
    """The README and what its Badges row says; None without one."""
    found = [(detail.subject, detail.text) for detail in badges(make_context(root))]
    return found[0] if found else None


def _run(files: Mapping[str, str], *, ci: Mapping[str, str] = WORKFLOW) -> tuple[str, str] | None:
    with temp_project({**ci, **files}) as root:
        return _shown(root)


class BadgesTests(unittest.TestCase):
    def test_the_well_configured_fixture_shows_both_kinds(self) -> None:
        found = _shown(FIXTURES / "well_configured_rust")
        self.assertEqual(found, ("README.md", "CI: GitHub Actions; quality: Codecov"))
        self.assertEqual(
            [detail.group for detail in badges(make_context(FIXTURES / "well_configured_rust"))], ["Badges"]
        )

    def test_without_a_readme_or_a_badge_in_it_nothing_is_shown(self) -> None:
        self.assertIsNone(_run({"docs/guide.md": CI_BADGE}))
        self.assertIsNone(_run({"README.md": "# app\n"}))

    def test_a_readme_in_any_documentation_markup_is_the_readme(self) -> None:
        for name in ("README.asciidoc", "README.textile", "README.pod", "README.rdoc", "README"):
            with self.subTest(name=name):
                self.assertEqual(_run({name: f"= cowboy\n{CI_BADGE}"}), (name, "CI: GitHub Actions"))

    def test_each_kind_is_shown_alone(self) -> None:
        self.assertEqual(_run({"README.md": CI_BADGE}), ("README.md", "CI: GitHub Actions"))
        self.assertEqual(_run({"README.md": QUALITY_BADGE}), ("README.md", "quality: Codecov"))

    def test_recognises_the_badges_of_every_ci_provider(self) -> None:
        badges = {
            "GitHub Actions": "https://img.shields.io/github/actions/workflow/status/o/r/ci.yml",
            "GitLab CI": "https://gitlab.com/o/r/badges/main/pipeline.svg",
            "Azure Pipelines": "https://dev.azure.com/o/p/_apis/build/status/r",
            "AppVeyor": "https://ci.appveyor.com/api/projects/status/abc",
            "CircleCI": "https://dl.circleci.com/status-badge/img/gh/o/r/tree/main.svg",
            "Travis CI": "https://app.travis-ci.com/o/r.svg?branch=main",
            "Jenkins": "https://ci.example.com/buildStatus/icon?job=r",
            "Buildkite": "https://badge.buildkite.com/abc.svg",
            "Drone": "https://drone.example.com/api/badges/o/r/status.svg",
            "Cirrus CI": "https://api.cirrus-ci.com/github/o/r.svg",
            "Woodpecker": "https://ci.example.com/api/badges/42/status.svg",
        }
        for provider, url in badges.items():
            with self.subTest(provider):
                configuration = {CONFIGURATIONS[provider]: "{}\n"} if provider in CONFIGURATIONS else WORKFLOW
                found = _run({"README.md": f"![build]({url}) {SERVICE_BADGE}"}, ci=configuration)
                self.assertEqual(found, ("README.md", f"CI: {provider}; quality: SonarCloud"))

    def test_a_badge_of_a_ci_the_project_does_not_configure_is_stale(self) -> None:
        """A CircleCI badge with no .circleci/ shows no status of the CI that runs: it is no CI badge, and the row says
        why."""
        circleci = "![build](https://circleci.com/gh/o/r.svg?style=shield)"
        found = _run({"README.md": f"{circleci} {QUALITY_BADGE}"})
        expected = "quality: Codecov; the CircleCI badge is of a CI the project does not configure"
        self.assertEqual(found, ("README.md", expected))

    def test_a_badge_of_a_ci_configured_outside_the_repository_counts(self) -> None:
        """Badges of CIs that need no file in the repository (AppVeyor, Jenkins, Buildkite, Azure Pipelines, OCaml-CI,
        Read the Docs) show the project's CI."""
        for provider, url in (
            ("AppVeyor", "https://ci.appveyor.com/api/projects/status/abc"),
            ("Jenkins", "https://ci.example.com/buildStatus/icon?job=r"),
            ("OCaml-CI", "https://img.shields.io/endpoint?url=https://ocaml.ci.dev/badge/o/r/main&logo=ocaml"),
            # Read the Docs builds the documentation site on its own service (#240).
            ("Read the Docs", "https://readthedocs.org/projects/cpython-devguide/badge/"),
            ("Read the Docs", "https://img.shields.io/readthedocs/pip"),
        ):
            with self.subTest(provider):
                found = _run({"README.md": f'<img src="{url}" alt="build"> {SERVICE_BADGE}'}, ci={})
                self.assertEqual(found, ("README.md", f"CI: {provider}; quality: SonarCloud"))

    def test_a_coverage_badge_no_ci_step_uploads_to_is_noted(self) -> None:
        """A Codecov or Coveralls badge shows what CI uploads: with no upload it shows nothing of the code, and the row
        says so, as for a CI badge with no configuration (#723). Other quality services read the repository."""
        coveralls = "![c](https://coveralls.io/repos/github/o/r/badge.svg)"
        found = _run({"README.md": f"{CI_BADGE} {QUALITY_BADGE} {coveralls} {SERVICE_BADGE}"}, ci=BARE)
        expected = (
            "CI: GitHub Actions; quality: Codecov, Coveralls, SonarCloud; the Codecov badge is of a service no CI step"
            " uploads to; the Coveralls badge is of a service no CI step uploads to"
        )
        self.assertEqual(found, ("README.md", expected))
        for step in (
            "uses: codecov/codecov-action@v5",
            "uses: codecov/codecov-action@v5@x",  # an action is named by what comes before the first `@`
            "run: codecov upload-process",
        ):
            with self.subTest(step=step):
                workflow = {".github/workflows/ci.yml": BARE[".github/workflows/ci.yml"] + f"      - {step}\n"}
                found = _run({"README.md": f"{CI_BADGE} {QUALITY_BADGE}"}, ci=workflow)
                self.assertEqual(found, ("README.md", "CI: GitHub Actions; quality: Codecov"))

    def test_recognises_quality_badges(self) -> None:
        badges = {
            "Codecov": "https://img.shields.io/codecov/c/github/o/r",
            "Coveralls": "https://coveralls.io/repos/github/o/r/badge.svg",
            "SonarCloud": "https://sonarcloud.io/api/project_badges/measure?project=r&metric=alert_status",
            "Codacy": "https://app.codacy.com/project/badge/Grade/abc",
            "Code Climate": "https://api.codeclimate.com/v1/badges/abc/maintainability",
            "DeepSource": "https://app.deepsource.com/gh/o/r.svg/?label=active+issues",
            "Coverity Scan": "https://scan.coverity.com/projects/42/badge.svg",
            "OpenSSF Scorecard": "https://api.scorecard.dev/projects/github.com/o/r/badge",
            "OpenSSF Best Practices": "https://www.bestpractices.dev/projects/42/badge",
        }
        for service, url in badges.items():
            with self.subTest(service):
                found = _run({"README.md": f"{CI_BADGE} ![quality]({url})"})
                self.assertEqual(found, ("README.md", f"CI: GitHub Actions; quality: {service}"))

    def test_recognises_scrutinizer_badges(self) -> None:
        """Scrutinizer's quality score and coverage badges, and shields.io's (upstream #486)."""
        for url in (
            "https://scrutinizer-ci.com/g/filp/whoops/badges/quality-score.png?s=6225c36f",
            "https://scrutinizer-ci.com/g/filp/whoops/badges/coverage.png?s=711feb20",
            "https://img.shields.io/scrutinizer/quality/g/filp/whoops",
        ):
            with self.subTest(url):
                found = _run({"README.md": f"{CI_BADGE} ![quality]({url})"})
                self.assertEqual(found, ("README.md", "CI: GitHub Actions; quality: Scrutinizer"))

    def test_the_readme_is_found_where_forges_look_for_it(self) -> None:
        for path in ("README.rst", "readme.md", "README", ".github/README.md", "docs/README.md"):
            with self.subTest(path):
                self.assertEqual(
                    _run({path: f"{CI_BADGE}\n{QUALITY_BADGE}\n"}), (path, "CI: GitHub Actions; quality: Codecov")
                )

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_badge_of_another_repository_is_not_the_projects(self) -> None:
        """Other repositories' badges in a comparison table are not the project's (#240); one naming the project's
        repository, or outside a comparison table, counts."""
        readme = (
            "| | got | ky | node-fetch |\n|-|-|-|-|\n"
            "| Coverage | TBD | [![][kc]][k4] | [![][nc]][n4] |\n| Build | [![][gb]][g5] | | |\n\n"
            "[kc]: https://img.shields.io/codecov/c/github/sindresorhus/ky?color=0b9062&label\n"
            "[nc]: https://img.shields.io/coveralls/github/bitinn/node-fetch?label\n"
            "[gb]: https://github.com/sindresorhus/got/actions/workflows/main.yml/badge.svg\n"
        )
        own = (
            "![codecov](https://img.shields.io/codecov/c/github/sindresorhus/got)\n"
            "![ci](https://img.shields.io/github/actions/workflow/status/sindresorhus/got/ci.yml)\n"
        )
        cases = {
            readme: "CI: GitHub Actions",
            readme + own: "CI: GitHub Actions; quality: Codecov",
            own: "CI: GitHub Actions; quality: Codecov",
            # junit5's badge names the repository's new name, junit-framework: outside a comparison it is its own.
            "![ci](https://github.com/sindresorhus/got-next/actions/workflows/ci.yml/badge.svg)\n": (
                "CI: GitHub Actions"
            ),
        }
        for text, expected in cases.items():
            with self.subTest(text=text[:40]), temp_project({**WORKFLOW, "readme.md": text}) as root:
                git(root, "init", "-q")
                git(root, "remote", "add", "origin", "git@github.com:sindresorhus/got.git")
                git(root, "add", ".")
                self.assertEqual(_shown(root), ("readme.md", expected))

    def test_in_a_comparison_row_the_projects_own_badge_is_kept_whatever_its_case(self) -> None:
        """A row naming two repositories drops the URLs without the project's name; a row naming one keeps them."""
        own = "https://img.shields.io/codecov/c/github/Sindresorhus/GOT.git"
        other = "https://img.shields.io/codecov/c/github/sindresorhus/ky"
        for row, expected in (
            (f"| ![]({own}) | ![]({other}) |", "quality: Codecov"),
            (f"| ![]({other}) |", "quality: Codecov"),  # one repository: no comparison
            # Two repositories of one name are still two: both badges are another project's.
            (f"| ![]({other}) | ![](https://img.shields.io/codecov/c/github/someone/ky) |", None),
        ):
            with self.subTest(row=row), temp_project({**WORKFLOW, "README.md": f"# got\n\n{row}\n"}) as root:
                git(root, "init", "-q")
                git(root, "remote", "add", "origin", "git@github.com:sindresorhus/got.git")
                shown = _shown(root)
                self.assertEqual(shown and shown[1], expected)

    def test_several_of_a_kind_are_listed_and_kept_as_data(self) -> None:
        travis = "![travis](https://app.travis-ci.com/o/r.svg?branch=main)"
        coveralls = "![coveralls](https://coveralls.io/repos/github/o/r/badge.svg)"
        files = {
            ".travis.yml": "language: c\n",
            "README.md": f"# app\n{CI_BADGE}{travis}\n{QUALITY_BADGE}{coveralls}\n",
        }
        with temp_project({**WORKFLOW, **files}) as root:
            [detail] = badges(make_context(root))
        self.assertEqual(detail.text, "CI: GitHub Actions, Travis CI; quality: Codecov, Coveralls")
        self.assertEqual(detail.data, {"ci": ["GitHub Actions", "Travis CI"], "quality": ["Codecov", "Coveralls"]})
