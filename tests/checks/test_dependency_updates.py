from __future__ import annotations

import json
import unittest
from collections.abc import Mapping

from project_validator.checks.dependency_updates import dependency_updates
from project_validator.core import Options, Result, Status
from project_validator.facts import Origin, PartlyRead, Unknown
from project_validator.facts.dependencies import known_package_managers
from project_validator.facts.updates import (
    AZURE_IMAGES,
    AZURE_REPOSITORIES,
    AZURE_TASKS,
    CIRCLECI_IMAGES,
    CIRCLECI_ORBS,
    COMPOSE_IMAGES,
    DOCKERFILE_IMAGES,
    GITHUB_ACTIONS,
    GITHUB_IMAGES,
    GITLAB_COMPONENTS,
    GITLAB_IMAGES,
    GITLAB_PROJECT_INCLUDES,
    PRE_COMMIT_HOOKS,
    UpdatesNothing,
    versioned_image,
)
from project_validator.parsing import Span
from project_validator.policy_tables import load
from project_validator.questions.updates import reused_answers, updated_by
from project_validator.tools.updaters import _dependabot
from tests.support import GITHUB_WORKFLOW, github_action, make_context, temp_project

PYTHON = {"pyproject.toml": "[project]\nname = 'a'\ndependencies = ['requests']\n", "a.py": "import requests\n"}
NPM = {"web/package.json": json.dumps({"dependencies": {"left-pad": "1.0.0"}}), "web/index.js": "\n"}
MAVEN = {
    "src/main/java/A.java": "class A {}\n",
    "pom.xml": "<project><dependencies><dependency><artifactId>a</artifactId></dependency></dependencies></project>",
}
R_PACKAGE = {"DESCRIPTION": "Package: a\nVersion: 1.0\nImports: dplyr\n", "R/a.R": "f <- function() 1\n"}
CHECKOUT = github_action("actions/checkout@v4")
RUN_ONLY = {
    GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": {"b": {"runs-on": "ubuntu-latest", "steps": [{"run": "make"}]}}})
}
COMPOSITE = {
    **github_action("./.github/actions/setup"),
    ".github/actions/setup/action.yml": "runs:\n  using: composite\n  steps:\n    - uses: actions/setup-python@v5\n",
}
CIRCLECI = {
    ".circleci/config.yml": (
        "version: 2.1\n"
        "orbs:\n"
        "  node: circleci/node@5.1.0\n"
        "jobs:\n"
        "  b:\n"
        "    docker: [{image: cimg/base:current}]\n"
        "    steps: [checkout]\n"
    )
}
GITLAB = {
    ".gitlab-ci.yml": (
        "include:\n"
        "  - component: gitlab.com/org/c/build@1.2\n"
        "  - project: org/templates\n"
        "    ref: v1\n"
        "    file: a.yml\n"
        "b:\n"
        "  script: make\n"
    )
}
AZURE = {
    "azure-pipelines.yml": (
        "resources:\n"
        "  repositories:\n"
        "    - repository: t\n"
        "      type: github\n"
        "      name: org/templates\n"
        "      ref: refs/tags/v1\n"
        "steps:\n"
        "  - script: make\n"
    )
}
PRE_COMMIT = {
    ".pre-commit-config.yaml": (
        "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.6.0\n    hooks: [{id: ruff}]\n"
    )
}


def dependabot(
    *entries: tuple[str, str], cooldown: bool = True, settings: Mapping[str, object] | None = None
) -> dict[str, str]:
    """A Dependabot configuration with an entry per (ecosystem, directory), each with a cooldown unless not wanted,
    and `settings`."""
    wait = {"cooldown": {"default-days": 7}} if cooldown else {}
    updates = [
        {
            "package-ecosystem": ecosystem,
            "directory": directory,
            "schedule": {"interval": "weekly"},
            **wait,
            **(settings or {}),
        }
        for ecosystem, directory in entries
    ]
    return {".github/dependabot.yml": json.dumps({"version": 2, "updates": updates})}


def renovate(**settings: object) -> dict[str, str]:
    """Renovate's settings, with a minimum release age unless they set one."""
    return {"renovate.json": json.dumps({"minimumReleaseAge": "3 days", **settings})}


def run(files: Mapping[str, str], options: Options | None = None) -> Result:
    with temp_project(files) as root:
        return dependency_updates.run(make_context(root, options))


class UnitsTests(unittest.TestCase):
    """An updater counts for the dependencies it updates, in each unit (upstream #581)."""

    def test_an_entry_for_another_ecosystem_does_not_update_the_python_dependencies(self) -> None:
        result = run({**PYTHON, **dependabot(("npm", "/"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "the dependencies in pyproject.toml (Python packages) are not updated")
        self.assertIn("add an entry for `pip` or `uv` in `/` to the Dependabot configuration", result.details)

    def test_devcontainers_alone_leave_the_actions_of_an_r_project_unupdated(self) -> None:
        """Nothing updates R packages, so only the workflow's actions are judged."""
        result = run({**R_PACKAGE, **CHECKOUT, **dependabot(("devcontainers", "/"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, f"the references in {GITHUB_WORKFLOW} are not updated")
        self.assertIn("add an entry for `github-actions` in `/` to the Dependabot configuration", result.details)

    def test_r_packages_are_not_judged_even_with_renovate(self) -> None:
        for files in (dependabot(("devcontainers", "/")), renovate()):
            with self.subTest(files=files):
                result = run({**R_PACKAGE, **files})
                self.assertEqual(result, Result.skipped("no updater can update the dependencies (R packages)"))

    def test_passes_when_every_unit_and_the_actions_are_updated(self) -> None:
        files = {**PYTHON, **NPM, **CHECKOUT, **dependabot(("pip", "/"), ("npm", "/web"), ("github-actions", "/"))}
        result = run(files)
        self.assertEqual(result.status, Status.PASS, result)
        self.assertEqual(
            result.message,
            "packages: JavaScript: the dependencies are updated by Dependabot (npm); Python: the dependencies are "
            "updated by Dependabot (pip); GitHub Actions: the references are updated by Dependabot (github-actions)",
        )
        places = {(place.ecosystem, place.unit) for place in result.places}
        self.assertEqual(places, {("Python", "."), ("JavaScript", "web"), (GITHUB_ACTIONS, ".")})

    def test_warns_when_releases_are_adopted_at_once(self) -> None:
        result = run({**PYTHON, **dependabot(("pip", "/"), cooldown=False)})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(
            result.message, "the dependencies are updated by Dependabot (pip), but releases are adopted at once"
        )
        self.assertEqual(
            result.details[-2:],
            (
                "Dependabot (pip): no cooldown",
                "wait before adopting a release, so a compromised one can be caught first: Dependabot `cooldown` "
                "(default-days), Renovate `minimumReleaseAge`",
            ),
        )

    def test_each_manifest_is_one_item_of_its_own_cause(self) -> None:
        """The workflow and a composite action each count once (#939): absent where nothing updates it, core-only
        where releases are adopted at once."""
        steps = [{"uses": "actions/checkout@v4"}, {"uses": "./.github/actions/setup"}]
        workflow = {
            GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": {"b": {"runs-on": "ubuntu-latest", "steps": steps}}})
        }
        files = {**COMPOSITE, **workflow}
        found = run({**files, **dependabot(("github-actions", "/"))})
        self.assertEqual((found.status, dict(found.histogram)), (Status.FAIL, {("absent",): 0.5, (): 0.5}))
        weekly = {"package-ecosystem": "github-actions", "schedule": {"interval": "weekly"}}
        updates = [
            {**weekly, "directory": "/", "cooldown": {"default-days": 7}},
            {**weekly, "directory": "/.github/actions/setup"},
        ]
        config = {".github/dependabot.yml": json.dumps({"version": 2, "updates": updates})}
        hasty = run({**files, **config})
        self.assertEqual((hasty.status, dict(hasty.histogram)), (Status.WARN, {("core-only",): 0.5, (): 0.5}))

    def test_renovate_s_minimum_release_age_preset_is_a_cooldown(self) -> None:
        files = {"renovate.json": json.dumps({"extends": ["security:minimumReleaseAgeNpm"]})}
        self.assertEqual(run({**PYTHON, **files}).status, Status.PASS)

    def test_each_unit_names_what_it_misses(self) -> None:
        result = run({**PYTHON, **NPM, **dependabot(("pip", "/"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("the dependencies in web/package.json (npm packages) are not updated", result.message)
        self.assertIn(
            ("JavaScript: add an entry for `npm`, `bun` or `deno` in `/web` to the Dependabot configuration"),
            result.details,
        )
        self.assertEqual(
            {place.unit: place.result.status for place in result.places}, {".": Status.PASS, "web": Status.FAIL}
        )

    def test_an_entry_updates_its_directory_and_those_below_it(self) -> None:
        self.assertEqual(run({**NPM, **dependabot(("npm", "/"))}).status, Status.PASS)
        self.assertEqual(run({**NPM, **dependabot(("npm", "/docs"))}).status, Status.FAIL)

    def test_directories_may_be_globs(self) -> None:
        entry = {"package-ecosystem": "npm", "directories": ["/w*"], "cooldown": {"default-days": 7}}
        files = {**NPM, ".github/dependabot.yml": json.dumps({"version": 2, "updates": [entry]})}
        self.assertEqual(run(files).status, Status.PASS)

    def test_scala_steward_updates_maven_but_not_actions(self) -> None:
        """Scala Steward documents Maven, Mill, sbt and Scala CLI; not GitHub Actions."""
        steward = {".scala-steward.conf": "updates.pin = []\n"}
        # Scala Steward sets no cooldown: releases are adopted at once, as with any updater left without one.
        updated = run({**MAVEN, **steward})
        self.assertEqual(
            (updated.status, updated.message),
            (Status.WARN, "the dependencies are updated by Scala Steward, but releases are adopted at once"),
        )
        self.assertEqual(run({**CHECKOUT, **steward}).status, Status.FAIL)
        action = run({**MAVEN, **github_action("scala-steward-org/scala-steward-action@v2")})
        self.assertIn("packages: the dependencies are updated by Scala Steward", action.message)


class ReusedTests(unittest.TestCase):
    """What CI and pre-commit reuse at a version is updated by an updater that handles it (upstream #623)."""

    def test_workflows_that_reuse_nothing_are_not_asked(self) -> None:
        for files in (RUN_ONLY, github_action("./.github/actions/local")):
            with self.subTest(files=files):
                self.assertEqual(run({**PYTHON, **files, **dependabot(("pip", "/"))}).status, Status.PASS)

    def test_a_composite_action_needs_its_own_directory(self) -> None:
        result = run({**COMPOSITE, **dependabot(("github-actions", "/"))})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "the references in .github/actions/setup/action.yml are not updated")
        self.assertIn(
            "add an entry for `github-actions` in `/.github/actions/setup` to the Dependabot configuration",
            result.details,
        )
        for directories in (["/", "/.github/actions/setup"], ["/", "/.github/actions/*"]):
            entry = {
                "package-ecosystem": "github-actions",
                "directories": directories,
                "schedule": {"interval": "weekly"},
                "cooldown": {"default-days": 7},
            }
            files = {**COMPOSITE, ".github/dependabot.yml": json.dumps({"version": 2, "updates": [entry]})}
            with self.subTest(directories=directories):
                self.assertEqual(run(files).status, Status.PASS)

    def test_the_workflows_need_github_actions_at_the_root(self) -> None:
        self.assertEqual(run({**CHECKOUT, **dependabot(("github-actions", "/"))}).status, Status.PASS)
        self.assertEqual(run({**CHECKOUT, **dependabot(("github-actions", "/.github"))}).status, Status.FAIL)

    def test_circleci_orbs_are_updated_by_renovate(self) -> None:
        result = run(CIRCLECI)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("add a Renovate configuration (renovate.json)", result.details)
        self.assertIn(CIRCLECI_ORBS, {place.ecosystem for place in result.places})
        self.assertEqual(run({**CIRCLECI, **renovate()}).message, "the references are updated by Renovate")

    def test_gitlab_components_and_project_includes_are_updated_by_renovate(self) -> None:
        self.assertEqual(run({**GITLAB, **renovate()}).status, Status.PASS)
        only_npm = run({**GITLAB, **renovate(enabledManagers=["npm"])})
        self.assertEqual(only_npm.status, Status.FAIL)
        self.assertEqual({place.ecosystem for place in only_npm.places}, {GITLAB_COMPONENTS, GITLAB_PROJECT_INCLUDES})
        self.assertIn("turn on Renovate's `gitlabci` manager", only_npm.details[0] + only_npm.details[1])

    def test_a_renovate_manager_off_by_default_needs_turning_on(self) -> None:
        result = run({**AZURE, **renovate()})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.places[0].ecosystem, AZURE_REPOSITORIES)
        self.assertIn("turn on Renovate's `azure-pipelines` manager", result.details)
        self.assertEqual(run({**AZURE, **renovate(**{"azure-pipelines": {"enabled": True}})}).status, Status.PASS)

    def test_pre_commit_hooks(self) -> None:
        self.assertEqual(run({**PRE_COMMIT, **dependabot(("pre-commit", "/"))}).status, Status.PASS)
        self.assertEqual(run({**PRE_COMMIT, **renovate()}).status, Status.FAIL)
        self.assertEqual(run({**PRE_COMMIT, **renovate(**{"pre-commit": {"enabled": True}})}).status, Status.PASS)
        with_ci = {".pre-commit-config.yaml": PRE_COMMIT[".pre-commit-config.yaml"] + "ci:\n  skip: []\n"}
        self.assertEqual(
            run(with_ci).message, "the references are updated by pre-commit.ci, but releases are adopted at once"
        )
        self.assertEqual(run({**PRE_COMMIT, **dependabot(("pip", "/"))}).places[0].ecosystem, PRE_COMMIT_HOOKS)

    def test_local_pre_commit_hooks_are_not_asked(self) -> None:
        local = {
            ".pre-commit-config.yaml": (
                "repos:\n  - repo: local\n    hooks: [{id: a, name: a, entry: a, language: system}]\n"
            )
        }
        self.assertEqual(run(local).status, Status.SKIP)

    def test_renovate_turned_off_updates_nothing(self) -> None:
        self.assertEqual(run({**PYTHON, **renovate(enabled=False)}).status, Status.FAIL)
        self.assertEqual(run({**PYTHON, **renovate(enabledManagers=["npm"])}).status, Status.FAIL)

    def test_dependabot_switched_off_updates_nothing_and_the_setting_is_named(self) -> None:
        ignore_all = {"ignore": [{"dependency-name": "*"}]}
        for settings, setting in (
            ({"open-pull-requests-limit": 0}, "`open-pull-requests-limit: 0`"),
            ({"open-pull-requests-limit": "0"}, "`open-pull-requests-limit: 0`"),
            (ignore_all, "an `ignore` of every dependency, `dependency-name: *`"),
            ({"ignore": [{"dependency-name": "**"}]}, "an `ignore` of every dependency, `dependency-name: **`"),
        ):
            with self.subTest(settings=settings):
                result = run({**PYTHON, **dependabot(("pip", "/"), settings=settings)})
                self.assertEqual(
                    (result.status, result.message, result.details),
                    (
                        Status.FAIL,
                        "the dependencies in pyproject.toml (Python packages) are not updated",
                        (f"switch on Dependabot's `pip` entry (it has {setting})", ".github/dependabot.yml"),
                    ),
                )

    def test_dependabot_ignoring_some_updates_or_another_manager_s_still_updates(self) -> None:
        for rule in (
            {"dependency-name": "*", "update-types": ["version-update:semver-major"]},
            {"dependency-name": "*", "versions": [">=2"]},
            {"dependency-name": "requests*"},
            "*",
        ):
            with self.subTest(rule=rule):
                files = {
                    **PYTHON,
                    **dependabot(("pip", "/"), settings={"ignore": [rule], "open-pull-requests-limit": 5}),
                }
                self.assertEqual(run(files).status, Status.PASS)
        # An entry switched off for another manager leaves this one updated.
        weekly = {"directory": "/", "schedule": {"interval": "weekly"}, "cooldown": {"default-days": 7}}
        ignore_all = {"ignore": [{"dependency-name": "*"}]}
        updates = [{"package-ecosystem": "pip", **weekly}, {"package-ecosystem": "npm", **weekly, **ignore_all}]
        config = {".github/dependabot.yml": json.dumps({"version": 2, "updates": updates})}
        self.assertEqual(run({**PYTHON, **config}).status, Status.PASS)
        # A switched-off entry for another directory is not the one to switch on.
        elsewhere = dependabot(("pip", "/docs"), settings={"open-pull-requests-limit": 0})
        self.assertEqual(
            run({**PYTHON, **elsewhere}).details,
            ("add an entry for `pip` or `uv` in `/` to the Dependabot configuration", ".github/dependabot.yml"),
        )

    def test_with_no_updater_the_hint_names_each_that_could_update(self) -> None:
        self.assertEqual(
            run(AZURE).details,
            ("add a Renovate configuration (renovate.json) and turn on Renovate's `azure-pipelines` manager",),
        )
        self.assertEqual(
            run(PRE_COMMIT).details,
            (
                "add .github/dependabot.yml with an entry for `pre-commit` in `/`; or add a Renovate configuration "
                "(renovate.json) and turn on Renovate's `pre-commit` manager; or run pre-commit.ci, whose autoupdate "
                "updates the hooks",
            ),
        )
        # Renovate configured cannot update vcpkg: Dependabot is the way.
        vcpkg = {"vcpkg.json": json.dumps({"dependencies": ["fmt"]}), "a.cpp": "int main() {}\n", **renovate()}
        self.assertEqual(
            run(vcpkg).details, ("add .github/dependabot.yml with an entry for `vcpkg` in `/`", "renovate.json")
        )

    def test_each_dependabot_entry_is_placed_where_it_is_written(self) -> None:
        entries = "  - package-ecosystem: pip\n    directory: /\n  - package-ecosystem: npm\n    directory: /web\n"
        path = ".github/dependabot.yml"
        self.assertEqual(
            [fact.origin for fact in _dependabot(path, f"version: 2\nupdates:\n{entries}")],
            [
                Origin(path=path, at=("updates", 0), span=Span(3, 5, 5, 3)),
                Origin(path=path, at=("updates", 1), span=Span(5, 5, 7, 1)),
            ],
        )

    def test_a_dependabot_file_that_is_not_a_configuration_updates_nothing(self) -> None:
        [unread] = _dependabot(".github/dependabot.yml", "updates: [\n")
        self.assertIsInstance(unread, Unknown)
        self.assertIn("expected the node content", unread.reason if isinstance(unread, Unknown) else "")
        self.assertEqual(
            list(_dependabot(".github/dependabot.yml", "- a list\n")),
            [UpdatesNothing(origin=Origin(path=".github/dependabot.yml"), updater="Dependabot")],
        )

    def test_renovate_settings_it_cannot_read_take_its_defaults(self) -> None:
        files = {**PYTHON, "renovate.json5": "{ extends: ['config:recommended'] }\n"}
        self.assertEqual(
            run(files).message, "the dependencies are updated by Renovate, but releases are adopted at once"
        )
        with temp_project(files) as root:
            noted = [fact for fact in make_context(root).facts.of(PartlyRead) if fact.origin.path == "renovate.json5"]
        self.assertEqual(len(noted), 1)


class ImagesTests(unittest.TestCase):
    """Container images named at a version are reused too: by CI jobs, Dockerfiles and Compose files (upstream #623)."""

    def test_a_versioned_image_has_a_tag_or_a_digest(self) -> None:
        for image in ("postgres:16", "ghcr.io/org/a:1.2", "python@sha256:" + "a" * 64, "localhost:5000/a:1"):
            with self.subTest(image=image):
                self.assertTrue(versioned_image(image))
        for image in ("postgres", "postgres:latest", "localhost:5000/a", "${BASE}:1", ""):
            with self.subTest(image=image):
                self.assertFalse(versioned_image(image))

    def test_the_images_ci_jobs_run_in_are_updated_by_renovate(self) -> None:
        job = {"runs-on": "ubuntu-latest", "container": "python:3.13", "services": {"db": {"image": "postgres:16"}}}
        github = {GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": {"b": {**job, "steps": [{"run": "make"}]}}})}
        gitlab = {".gitlab-ci.yml": "b:\n  image: python:3.13\n  services: [postgres:16]\n  script: make\n"}
        circleci = {
            ".circleci/config.yml": "version: 2.1\njobs:\n  b:\n    docker: [{image: cimg/python:3.13}]\n"
            "    steps: [checkout]\nworkflows:\n  w:\n    jobs: [b]\n"
        }
        for files, kind in ((github, GITHUB_IMAGES), (gitlab, GITLAB_IMAGES), (circleci, CIRCLECI_IMAGES)):
            with self.subTest(kind=kind):
                result = run(files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual([place.ecosystem for place in result.places], [kind])
                self.assertEqual(run({**files, **renovate()}).status, Status.PASS)

    def test_a_docker_uses_is_an_image(self) -> None:
        result = run({**github_action("docker://alpine:3.20"), **dependabot(("github-actions", "/"))})
        self.assertEqual([place.ecosystem for place in result.places], [GITHUB_IMAGES])
        self.assertEqual(result.status, Status.FAIL)

    def test_an_untagged_docker_uses_is_not_judged(self) -> None:
        self.assertEqual(run(github_action("docker://alpine")).status, Status.SKIP)

    def test_files_that_do_not_parse_reuse_nothing(self) -> None:
        for path in ("compose.yaml", "action.yml"):
            with self.subTest(path=path):
                self.assertEqual(run({path: "services: [\n"}).status, Status.SKIP)

    def test_a_dependency_only_dependabot_updates_is_hinted_with_dependabot_alone(self) -> None:
        files = {"vcpkg.json": json.dumps({"name": "a", "dependencies": ["fmt"]}), "src/a.cpp": "int main() {}\n"}
        result = run(files)
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("add .github/dependabot.yml with an entry for `vcpkg` in `/`", result.details)
        self.assertNotIn("Renovate", " ".join(result.details))

    def test_a_docker_container_action_s_image(self) -> None:
        action = {"action.yml": "name: a\nruns:\n  using: docker\n  image: docker://alpine:3.20\n"}
        result = run(action)
        self.assertEqual([place.ecosystem for place in result.places], [GITHUB_IMAGES])
        self.assertEqual(run({**action, **renovate()}).status, Status.PASS)

    def test_azure_tasks_without_a_version_and_repositories_without_a_ref_are_not_judged(self) -> None:
        pipeline = (
            "resources:\n  repositories:\n    - repository: t\n      type: github\n      name: o/t\n    - x\n"
            "steps:\n  - task: Bash\n    inputs: {script: make}\n"
        )
        self.assertEqual(run({"azure-pipelines.yml": pipeline}).status, Status.SKIP)

    def test_azure_tasks_and_images_need_renovate_s_azure_manager(self) -> None:
        pipeline = {
            "azure-pipelines.yml": "container: python:3.13\nsteps:\n  - task: Bash@3\n    inputs: {script: make}\n"
        }
        result = run({**pipeline, **renovate()})
        self.assertEqual({place.ecosystem for place in result.places}, {AZURE_TASKS, AZURE_IMAGES})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(run({**pipeline, **renovate(**{"azure-pipelines": {"enabled": True}})}).status, Status.PASS)

    def test_dockerfile_base_images(self) -> None:
        dockerfile = (
            "ARG BASE=debian:12\nFROM ${BASE} AS base\nFROM python:3.13-slim AS build\nFROM build\nFROM scratch\n"
            "COPY --from=build /a /a\n"
        )
        files = {"docker/Dockerfile": dockerfile}
        result = run(files)
        self.assertEqual(result.message, "no automated dependency updates configured")
        self.assertIn(
            "add .github/dependabot.yml with an entry for `docker` in `/docker`; or add a Renovate configuration "
            "(renovate.json)",
            result.details,
        )
        self.assertEqual(run({**files, **dependabot(("docker", "/docker"))}).status, Status.PASS)
        self.assertEqual(run({**files, **dependabot(("docker", "/"))}).status, Status.FAIL)
        self.assertEqual(run({"Dockerfile": "FROM scratch\nCOPY a /a\n"}).status, Status.SKIP)

    def test_a_dockerfile_in_a_configuration_folder_is_asked_but_not_an_image_built_from_variables(self) -> None:
        files = {".devcontainer/Dockerfile": "FROM ubuntu:24.04\n"}
        self.assertEqual(run({**files, **dependabot(("docker", "/"))}).status, Status.FAIL)
        self.assertEqual(run({**files, **dependabot(("docker", "/.devcontainer"))}).status, Status.PASS)
        variant = {".devcontainer/Dockerfile": 'ARG VARIANT="focal"\nFROM ubuntu:${VARIANT}\n'}
        self.assertEqual(run(variant).status, Status.SKIP)

    def test_compose_images(self) -> None:
        files = {"compose.yaml": "services:\n  db:\n    image: postgres:16\n  app:\n    build: .\n"}
        self.assertEqual(run(files).places[0].ecosystem, COMPOSE_IMAGES)
        self.assertEqual(run({**files, **dependabot(("docker-compose", "/"))}).status, Status.PASS)

    def test_references_in_test_fixtures_are_not_asked(self) -> None:
        self.assertEqual(run({"tests/fixtures/app/Dockerfile": "FROM python:3.13\n"}).status, Status.SKIP)


class ConfigurationTests(unittest.TestCase):
    def test_fails_without_update_configuration(self) -> None:
        result = run({**PYTHON, **CHECKOUT})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "no automated dependency updates configured")
        self.assertIn(
            (
                "add .github/dependabot.yml with an entry for `pip` or `uv` in `/`; or "
                "add a Renovate configuration (renovate.json)"
            ),
            result.details,
        )
        self.assertIn(
            (
                "add .github/dependabot.yml with an entry for `github-actions` in `/`; "
                "or add a Renovate configuration (renovate.json)"
            ),
            result.details,
        )

    def test_a_dependabot_file_that_updates_nothing_is_no_configuration(self) -> None:
        """`updates: []` updates nothing (upstream #480)."""
        for text in ("version: 2\nupdates: []\n", "version: 2\n", "{}\n"):
            with self.subTest(text=text):
                result = run({**CHECKOUT, ".github/dependabot.yml": text})
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual(
                    result.message, "no automated dependency updates configured: .github/dependabot.yml updates nothing"
                )
                self.assertIn(".github/dependabot.yml has no `updates` entries, so it updates nothing", result.details)

    def test_each_file_that_updates_nothing_is_named(self) -> None:
        empty = "version: 2\nupdates: []\n"
        result = run({**CHECKOUT, ".github/dependabot.yml": empty, ".github/dependabot.yaml": empty})
        self.assertEqual(
            result.message,
            "no automated dependency updates configured: .github/dependabot.yaml, .github/dependabot.yml "
            "updates nothing",
        )

    def test_each_manifest_not_updated_is_named_and_the_configuration_given(self) -> None:
        result = run({**PYTHON, "requirements.txt": "requests\n", **dependabot(("npm", "/"))})
        self.assertEqual(
            result.message, "the dependencies in pyproject.toml, requirements.txt (Python packages) are not updated"
        )
        self.assertEqual(result.details[-1], ".github/dependabot.yml")

    def test_every_dependabot_and_renovate_location_counts(self) -> None:
        for path in (".github/dependabot.yaml", ".github/renovate.json", ".gitlab/renovate.json5", ".renovaterc"):
            with self.subTest(path=path):
                text = (dependabot(("github-actions", "/")) if "dependabot" in path else renovate()).popitem()[1]
                self.assertEqual(run({**CHECKOUT, path: text}).status, Status.PASS)

    def test_configuration_in_the_wrong_directory_does_not_count(self) -> None:
        files = {**CHECKOUT, "dependabot.yml": dependabot(("github-actions", "/"))[".github/dependabot.yml"]}
        self.assertEqual(run({**files, "docs/renovate.json": "{}\n"}).status, Status.FAIL)

    def test_a_dependabot_file_that_does_not_parse_is_unknown(self) -> None:
        files = {**PYTHON, ".github/dependabot.yml": "updates: [\n"}
        result = run(files)
        self.assertEqual(result.status, Status.UNKNOWN)
        self.assertTrue(any(detail.startswith("not read: the Dependabot settings") for detail in result.details))
        self.assertEqual(run(files, Options(allow_unknown=True)).status, Status.FAIL)
        # Renovate settles what the file could not.
        self.assertEqual(run({**files, **renovate()}).status, Status.PASS)

    def test_reused_references_with_a_dependabot_file_that_does_not_parse_are_unknown(self) -> None:
        files = {**CHECKOUT, ".github/dependabot.yml": "updates: [\n"}
        self.assertEqual(run(files).status, Status.UNKNOWN)
        self.assertEqual(run(files, Options(allow_unknown=True)).status, Status.FAIL)

    def test_an_entry_without_an_ecosystem_updates_nothing(self) -> None:
        files = {**CHECKOUT, ".github/dependabot.yml": "version: 2\nupdates:\n  - directory: /\n"}
        self.assertIn("has no `updates` entries, so it updates nothing", " ".join(run(files).details))

    def test_a_reused_answer_says_where_and_what_is_unknown(self) -> None:
        with temp_project(CHECKOUT) as root:
            (answer,) = reused_answers(make_context(root).facts)
        data = json.loads(json.dumps(answer.as_dict()))
        self.assertEqual((data["language"], data["unit"], data["unknowns"]), (GITHUB_ACTIONS, ".", []))
        self.assertEqual([updatable["subject"] for updatable in data["found"]], [GITHUB_ACTIONS])

    def test_nothing_to_update_is_not_judged(self) -> None:
        self.assertEqual(run({"a.py": "print(1)\n", **RUN_ONLY}).status, Status.SKIP)


class PolicyTableTests(unittest.TestCase):
    def test_every_subject_is_a_package_manager_or_a_kind_of_reference(self) -> None:
        managers = {manager.name for manager in known_package_managers()}
        kinds = {
            AZURE_IMAGES,
            AZURE_TASKS,
            CIRCLECI_IMAGES,
            COMPOSE_IMAGES,
            DOCKERFILE_IMAGES,
            GITHUB_IMAGES,
            GITLAB_IMAGES,
            GITHUB_ACTIONS,
            CIRCLECI_ORBS,
            GITLAB_COMPONENTS,
            GITLAB_PROJECT_INCLUDES,
            AZURE_REPOSITORIES,
            PRE_COMMIT_HOOKS,
        }
        self.assertLessEqual(set(load("dependency_updates")["updated_by"]), managers | kinds)

    def test_the_renovate_managers_off_by_default_are_named(self) -> None:
        named = {
            name
            for subject in load("dependency_updates")["updated_by"]
            for name in updated_by(subject).get("Renovate", ())
        }
        self.assertLessEqual(set(load("dependency_updates")["renovate"]["off_by_default"]), named)

    def test_what_no_updater_updates_is_not_named(self) -> None:
        self.assertEqual(updated_by("R packages"), {})
        self.assertEqual(updated_by("Cargo"), {"Dependabot": ("cargo",), "Renovate": ("cargo",)})


class UpdatersThatCannotWaitTests(unittest.TestCase):
    """Scala Steward's action and pre-commit.ci adopt releases at once: WARN, like any updater without a cooldown
    (docs/rules.md decision 2026-12-10, #888)."""

    def test_the_scala_steward_action_warns(self) -> None:
        result = run({**MAVEN, **github_action("scala-steward-org/scala-steward-action@v2")})
        self.assertIn(
            "packages: the dependencies are updated by Scala Steward, but releases are adopted at once", result.message
        )
        self.assertIn("packages: Scala Steward: no cooldown", result.details)

    def test_pre_commit_ci_warns(self) -> None:
        with_ci = {".pre-commit-config.yaml": PRE_COMMIT[".pre-commit-config.yaml"] + "ci:\n  skip: []\n"}
        result = run(with_ci)
        self.assertEqual(
            (result.status, result.message),
            (Status.WARN, "the references are updated by pre-commit.ci, but releases are adopted at once"),
        )
        self.assertIn("pre-commit.ci: no cooldown", result.details)

    def test_another_updater_that_waits_settles_it(self) -> None:
        with_ci = {".pre-commit-config.yaml": PRE_COMMIT[".pre-commit-config.yaml"] + "ci:\n  skip: []\n"}
        self.assertEqual(run({**with_ci, **dependabot(("pre-commit", "/"))}).status, Status.PASS)

    def test_a_cooldown_from_an_outside_preset_is_named(self) -> None:
        files = {**PYTHON, "renovate.json": json.dumps({"extends": ["github>o/presets"]})}
        self.assertIn("Renovate: cooldown depends on github>o/presets", run(files).details)
