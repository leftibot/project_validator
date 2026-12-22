from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.checks.action_pinning import action_pinning
from project_validator.core import Context, Options, Project, Result, Status
from project_validator.ecosystems.docker.tools import base_images
from project_validator.facts.updates import BaseImage, Reused
from project_validator.policy.pinning import DOCKER_HINT, HINT, IMAGE_HINT
from project_validator.questions import Answer
from project_validator.questions.pinning import (
    ARGUMENT,
    ARGUMENT_TAG,
    BRANCH,
    MADE_UP,
    SHORT,
    TAG,
    UNPINNED,
    image_pinning,
    pinned_steps,
    pinning,
    pinning_answer,
)
from tests.support import CI_FILES, FIXTURES, GITHUB_WORKFLOW, make_context, temp_project

COMMIT = "11d5960a326750d5838078e36cf38b85af677262"


def _workflow(*references: str) -> str:
    steps = "".join(f"      - uses: {reference}\n" for reference in references)
    return f"jobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n{steps}"


def _run(files: Mapping[str, str], *, allow_official_tags: bool = False) -> Result:
    with temp_project(files) as root:
        options = Options(allow_official_tags=allow_official_tags)
        return action_pinning.run(Context(Project(root), make_context(root).providers, options))


class PinningTests(unittest.TestCase):
    def test_classifies_how_a_reference_is_pinned(self) -> None:
        cases = {
            f"actions/checkout@{COMMIT}": None,
            "./.github/actions/setup": None,
            "docker://alpine@sha256:0123abcd": None,
            "docker://alpine:3.20": TAG,
            "docker://ghcr.io/owner/tool:v1": TAG,
            # No tag or `latest` fails, as for a base image (#891).
            "docker://alpine": UNPINNED,
            "docker://alpine:latest": UNPINNED,
            "docker://localhost:5000/tool": UNPINNED,
            "actions/checkout@v4": TAG,
            "actions/checkout@v4.2.2": TAG,
            "rhysd/actionlint@1.7.12": TAG,
            "owner/action@v2-beta": TAG,
            "actions/checkout@11d5960": SHORT,
            "dtolnay/rust-toolchain@stable": BRANCH,
            "owner/action@main": BRANCH,
            "owner/action@release/v1": BRANCH,
            "owner/action": UNPINNED,
            "owner/action@": UNPINNED,
            # A SHA that repeats a pattern is made up (upstream #480).
            f"actions/checkout@{'0' * 40}": MADE_UP,
            f"actions/checkout@{'a' * 40}": MADE_UP,
            f"actions/checkout@{'0123456789abcdef' * 2}01234567": MADE_UP,
            f"actions/checkout@{'0123456789' * 4}": MADE_UP,
        }
        for reference, expected in cases.items():
            with self.subTest(reference):
                self.assertEqual(pinning(reference), expected)

    def test_official_actions_may_be_pinned_to_tags_when_allowed(self) -> None:
        """The allowance is policy: the reference still classifies as a tag."""
        official = {GITHUB_WORKFLOW: _workflow("actions/checkout@v4", "github/codeql-action/init@v3")}
        self.assertEqual(_run(official).status, Status.WARN)
        self.assertEqual(_run(official, allow_official_tags=True).status, Status.PASS)
        third_party = {GITHUB_WORKFLOW: _workflow("codecov/codecov-action@v5")}
        self.assertEqual(_run(third_party, allow_official_tags=True).status, Status.WARN)
        branch = {GITHUB_WORKFLOW: _workflow("actions/checkout@main")}
        self.assertEqual(_run(branch, allow_official_tags=True).status, Status.FAIL)


class ActionPinningTests(unittest.TestCase):
    def test_applies_to_every_language(self) -> None:
        self.assertEqual(action_pinning.languages, frozenset())

    def test_passes_with_the_well_configured_fixture(self) -> None:
        result = action_pinning.run(make_context(FIXTURES / "well_configured_cpp"))
        self.assertEqual(result, Result.passed("all 7 actions are pinned to a commit"))

    def test_is_skipped_without_a_ci_provider_that_has_reusable_steps(self) -> None:
        for files in ({}, {".gitlab-ci.yml": "test:\n  script: make\n"}, {CI_FILES["Jenkins"]: ""}):
            with self.subTest(files=list(files)):
                self.assertEqual(
                    _run(files),
                    Result(
                        status=Status.SKIP,
                        message="no CI configuration with reusable steps, and no Dockerfile base image",
                    ),
                )

    def test_passes_when_ci_uses_only_local_actions(self) -> None:
        result = _run({GITHUB_WORKFLOW: _workflow("./.github/actions/setup"), ".gitlab-ci.yml": "t:\n  script: make\n"})
        self.assertEqual(result, Result.passed("CI uses no actions from other repositories"))

    def test_the_actions_a_local_composite_action_uses_are_counted(self) -> None:
        """Each action a local composite action uses counts once, however many jobs use it (fredwu/crawler, #489)."""
        setup = (
            "runs:\n  using: composite\n  steps:\n"
            "    - uses: erlef/setup-beam@v1.24.1\n"
            "    - uses: actions/cache/restore@v6.1.0\n"
            "    - run: mix deps.get\n      shell: bash\n"
            "    - uses: actions/cache/save@v6.1.0\n"
        )
        workflow = _workflow("actions/checkout@v7.0.1", "./.github/actions/setup")
        workflow += workflow.replace("jobs:\n  build:", "  test:")
        result = _run({GITHUB_WORKFLOW: workflow, ".github/actions/setup/action.yml": setup})
        self.assertEqual(result.message, "4 of 4 actions are pinned to a tag rather than a commit")
        self.assertIn(".github/actions/setup/action.yml: erlef/setup-beam@v1.24.1 (pinned to a tag)", result.details)

    def test_a_docker_image_with_no_tag_or_latest_fails(self) -> None:
        """As a base image does (docs/rules.md section 8; #891)."""
        for uses in ("docker://alpine", "docker://alpine:latest"):
            with self.subTest(uses=uses):
                result = _run({GITHUB_WORKFLOW: _workflow(f"actions/checkout@{COMMIT}", uses)})
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual(result.message, "1 of 2 actions is not pinned to a commit or digest")
                self.assertIn(f"{GITHUB_WORKFLOW}: {uses} (not pinned)", result.details)
                # A digest pins an image: its hint, not the actions' (#891).
                self.assertIn(DOCKER_HINT, result.details)
                self.assertNotIn(HINT, result.details)

    def test_warns_listing_the_actions_pinned_to_tags(self) -> None:
        result = _run(
            {GITHUB_WORKFLOW: _workflow(f"actions/checkout@{COMMIT}", "actions/setup-python@v5", "x/y@abc1234")}
        )
        self.assertEqual(
            result,
            Result.warned(
                "2 of 3 actions are not pinned to a full commit SHA",
                f"{GITHUB_WORKFLOW}: actions/setup-python@v5 (pinned to a tag)",
                f"{GITHUB_WORKFLOW}: x/y@abc1234 (pinned to an abbreviated commit)",
                HINT,
                cause="core-only",
            ),
        )
        self.assertEqual(
            _run({GITHUB_WORKFLOW: _workflow("actions/setup-python@v5")}, allow_official_tags=True).status, Status.PASS
        )

    def test_fails_when_an_action_follows_a_branch(self) -> None:
        workflow = _workflow("actions/checkout@v4", "dtolnay/rust-toolchain@stable", "actions/checkout@v4")
        result = _run(
            {
                GITHUB_WORKFLOW: workflow,
                ".github/workflows/release.yml": "jobs:\n  r:\n    uses: o/r/.github/workflows/r.yml\n",
            }
        )
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "3 of 3 actions and reusable workflows are not pinned to a commit")
        self.assertEqual(
            result.details[:3],
            (
                f"{GITHUB_WORKFLOW}: actions/checkout@v4 (pinned to a tag)",
                f"{GITHUB_WORKFLOW}: dtolnay/rust-toolchain@stable (pinned to a branch)",
                ".github/workflows/release.yml: o/r/.github/workflows/r.yml (not pinned)",
            ),
        )

    def test_fails_when_an_action_is_pinned_to_a_made_up_commit(self) -> None:
        result = _run({GITHUB_WORKFLOW: _workflow(f"actions/checkout@{'0' * 40}", f"o/r@{COMMIT}")})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "1 of 2 actions is not pinned to a commit")
        self.assertIn(
            f"{GITHUB_WORKFLOW}: actions/checkout@{'0' * 40} (pinned to a made-up commit: its SHA repeats a pattern)",
            result.details,
        )

    def test_a_workflow_that_does_not_parse_is_left_to_data_wellformed(self) -> None:
        files = {GITHUB_WORKFLOW: "jobs: [\n", ".github/workflows/b.yml": _workflow(f"a/b@{COMMIT}")}
        self.assertEqual(_run(files), Result.passed("1 action is pinned to a commit"))


DIGEST = "sha256:" + "ab" * 32


class BaseImagePinningTests(unittest.TestCase):
    """Dockerfiles' base images are pinned as actions are: digest PASS, tag WARN, no tag or `latest` FAIL (#689)."""

    def _run(self, dockerfile: str, *references: str) -> Result:
        return _run({GITHUB_WORKFLOW: _workflow(*references), ".devcontainer/Dockerfile": dockerfile})

    def test_a_base_image_is_pinned_to_a_digest(self) -> None:
        for image, how in (
            (f"alpine:3.20@{DIGEST}", None),
            (f"alpine@{DIGEST}", None),
            ("alpine:3.20", TAG),
            ("registry:5000/team/alpine:3.20", TAG),
            ("alpine", UNPINNED),
            ("alpine:latest", UNPINNED),
            ("registry:5000/team/alpine", UNPINNED),
            ("node:${NODE_MAJOR_VERSION}", ARGUMENT_TAG),
            ("registry:5000/team/node:$V", ARGUMENT_TAG),
            ("${BASE}", ARGUMENT),
            ("registry/${NAME}:3.20", ARGUMENT),
            (f"${{BASE}}:$V@{DIGEST}", None),
        ):
            with self.subTest(image=image):
                self.assertEqual(image_pinning(image), how)

    def test_each_level_as_for_actions(self) -> None:
        self.assertEqual(self._run(f"FROM alpine:3.20@{DIGEST}\n"), Result.passed("1 base image is pinned to a digest"))
        self.assertEqual(
            self._run("FROM alpine:3.20\n"),
            Result.warned(
                "1 base image is pinned to a tag rather than a digest",
                ".devcontainer/Dockerfile: alpine:3.20 (pinned to a tag)",
                IMAGE_HINT,
                cause="core-only",
            ),
        )
        failed = self._run("FROM alpine\n", f"actions/checkout@{COMMIT}", "actions/cache@v4")
        self.assertEqual(
            failed,
            Result.failed(
                "2 of 3 actions and base images are not pinned to a commit or digest",
                f"{GITHUB_WORKFLOW}: actions/cache@v4 (pinned to a tag)",
                ".devcontainer/Dockerfile: alpine (not pinned)",
                HINT,
                IMAGE_HINT,
            ),
        )

    def test_a_tag_only_a_build_argument_gives_is_no_pin(self) -> None:
        """compiler-explorer's devcontainer: `ARG NODE_MAJOR_VERSION` has no default (upstream #753)."""
        image = "mcr.microsoft.com/devcontainers/javascript-node:${NODE_MAJOR_VERSION}"
        expected = Result.failed(
            "1 base image is not pinned to a digest",
            f".devcontainer/Dockerfile: {image} (its tag is a build argument)",
            IMAGE_HINT,
        )
        self.assertEqual(self._run(f"ARG NODE_MAJOR_VERSION\n\nFROM {image}\n"), expected)
        named = self._run("ARG BASE=\nFROM $BASE\n")
        self.assertEqual(named.details[0], ".devcontainer/Dockerfile: $BASE (a build argument names it)")
        self.assertEqual(named.status, Status.FAIL)

    def test_global_args_fill_in_the_image_and_stages_are_not_images(self) -> None:
        dockerfile = (
            'ARG VARIANT="focal"\nFROM ubuntu:${VARIANT} AS build\nFROM build AS test\nFROM scratch\n'
            f"FROM ${{BASE}}@{DIGEST}\n"
        )
        result = self._run(dockerfile)
        self.assertEqual(result.message, "1 of 2 base images is pinned to a tag rather than a digest")
        self.assertIn(".devcontainer/Dockerfile: ubuntu:focal (pinned to a tag)", result.details)


class BaseImagesTests(unittest.TestCase):
    def test_each_from_s_image_as_written_and_filled_in(self) -> None:
        dockerfile = (
            'ARG VARIANT="XL"\nARG E=a=b\nARG GIVEN\nARG EMPTY=""\n'
            "FROM ubuntu:${VARIANT} AS one\nARG LATE=x\nFROM ${E}\nFROM img:${LATE}\n"
            "FROM $MISSING\nFROM\nFROM one\nFROM scratch\nFROM node:${GIVEN}\nFROM $EMPTY\n"
        )
        found = [(written, image, instruction.line) for written, image, instruction in base_images(dockerfile)]
        self.assertEqual(
            found,
            [
                ("ubuntu:${VARIANT}", "ubuntu:XL", 5),
                ("${E}", "a=b", 7),
                ("img:${LATE}", "img:${LATE}", 8),
                ("$MISSING", "$MISSING", 9),
                # An argument with no default is given when the image is built: it fills nothing in.
                ("node:${GIVEN}", "node:${GIVEN}", 13),
                ("$EMPTY", "$EMPTY", 14),
            ],
        )

    def test_the_facts_say_where_each_image_is(self) -> None:
        files = {".devcontainer/Dockerfile": "FROM alpine:3.20\nFROM ubuntu:${V}\n"}
        with temp_project(files) as root:
            facts = make_context(root).facts
        images = [
            (image.reference, image.origin.span.line if image.origin.span else 0) for image in facts.of(BaseImage)
        ]
        self.assertEqual(images, [("alpine:3.20", 1), ("ubuntu:${V}", 2)])
        reused = [(found.reference, found.origin.span is not None) for found in facts.of(Reused)]
        self.assertEqual(reused, [("alpine:3.20", True)])

    def test_base_images_are_asked_without_reusable_steps_and_tags_stay_loose(self) -> None:
        gitlab = {".gitlab-ci.yml": "test:\n  script: [make]\n"}
        self.assertEqual(
            _run({**gitlab, "Dockerfile": f"FROM alpine@{DIGEST}\n"}),
            Result.passed("1 base image is pinned to a digest"),
        )
        with temp_project({**gitlab, "Dockerfile": "FROM alpine:3.20\n"}) as root:
            answers = pinned_steps("Dockerfile", make_context(root).facts)
        answer = answers.units[0]
        self.assertEqual((answer.language, answer.answer, len(answer.references)), ("Dockerfile", Answer.NO, 1))
        tagged = {GITHUB_WORKFLOW: _workflow(f"actions/checkout@{COMMIT}"), "Dockerfile": "FROM alpine:3.20\n"}
        self.assertEqual(_run(tagged, allow_official_tags=True).status, Status.WARN)
        with temp_project({GITHUB_WORKFLOW: _workflow(f"actions/checkout@{COMMIT}")}) as root:
            self.assertEqual(pinned_steps("C++", make_context(root).facts).units[0].language, "C++")
        with temp_project({**gitlab, "Dockerfile": f"FROM alpine@{DIGEST}\n"}) as root:
            found = pinning_answer(make_context(root).facts)
        self.assertEqual((found.language, found.answer), ("", Answer.YES))

    def test_every_kind_is_named(self) -> None:
        workflow = _workflow(f"actions/checkout@{COMMIT}", f"org/repo/.github/workflows/ci.yml@{COMMIT}")
        result = _run({GITHUB_WORKFLOW: workflow, "Dockerfile": f"FROM alpine@{DIGEST}\n"})
        self.assertEqual(
            result.message, "all 3 actions, reusable workflows and base images are pinned to a commit or digest"
        )
