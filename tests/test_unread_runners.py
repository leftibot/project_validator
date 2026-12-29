"""Commands that run what the checkout does not show (a script a step writes, an Earthly target), recorded as
unknown so that a strict run says so instead of a confident answer, and a command run in a container image, read
as a command of the job (#195)."""

from __future__ import annotations

import unittest

from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.expansion import CONTAINER, IN_CONTAINER, Launched
from emptyproof.tools.unread_runners import DOCKER_RUN
from tests.support import github_steps, make_context, temp_project


def _commands(*steps: str) -> list[tuple[str, ...]]:
    with temp_project(github_steps(*steps)) as root:
        return [resolved(command) for command in make_context(root).facts.of(Command)]


def _unknowns(*steps: str, files: dict[str, str] | None = None) -> list[Unknown]:
    with temp_project({**(files or {}), **github_steps(*steps)}) as root:
        return [unknown for unknown in make_context(root).facts.of(Unknown) if unknown.hides == "commands"]


class MissingScriptTests(unittest.TestCase):
    def test_a_shell_script_not_in_the_repository_is_unknown(self) -> None:
        """A script one step downloads and the next runs is unknown."""
        [unknown] = _unknowns("run: curl -o ci/test.sh https://example.com/x", "run: ci/test.sh")
        self.assertEqual(unknown.subject, "the script ci/test.sh")
        self.assertIn("not in the repository", unknown.reason)

    def test_a_program_the_build_makes_is_not_a_missing_script(self) -> None:
        for line in (
            "run: ./build/app --selftest",
            "run: bin/tool",
            "run: '\"bash -x ./ci/test.sh\"'",
            "run: sh scripts/*.sh",
            "run: sh ':(exclude)tests/license.sh'",
        ):
            with self.subTest(line=line):
                self.assertEqual(_unknowns(line), [])

    def test_a_script_that_is_there_is_read(self) -> None:
        files = {"ci/test.sh": "#!/bin/sh\npytest\n"}
        self.assertEqual(_unknowns("run: ci/test.sh", files=files), [])


class DockerRunTests(unittest.TestCase):
    """`docker run IMAGE COMMAND` runs COMMAND in the image: it is read as a command of the job, as a launcher's is."""

    def test_the_command_run_in_a_container_image_is_read(self) -> None:
        for line, inner in (
            ('run: docker run --rm -v "$PWD:/doc" img ruff check .', ("ruff", "check", ".")),
            ('run: docker run -e "CI=$CI" -itv "$PWD":/code bats:test bats test/', ("bats", "test/")),
            ('run: docker run -itv "$PWD":/code --entrypoint bash bats:test test.sh', ("bash", "test.sh")),
            ("run: docker run --rm ${{ steps.vars.outputs.image }} ruff check .", ("ruff", "check", ".")),
        ):
            with self.subTest(line=line):
                self.assertIn(inner, _commands(line))

    def test_the_command_runs_in_the_container_whose_directories_are_not_known(self) -> None:
        """A command in a container of an image built from the checkout runs in an unknown directory, not outside the
        project (#482), as if the project were mounted where `docker run` runs."""
        line = "run: docker run img bash -euo pipefail -c 'cd /etc/app/test && exec bats unit.bats'"
        with temp_project(github_steps(line)) as root:
            facts = make_context(root).facts
        found = [(command.argv, command.directory) for command in facts.of(Command)]
        self.assertIn((("bash", "-euo", "pipefail", "-c", "cd /etc/app/test && exec bats unit.bats"), None), found)
        self.assertIn((("bats", "unit.bats"), f"{IN_CONTAINER}/etc/app/test"), found)

    def test_the_variables_it_passes_are_the_commands(self) -> None:
        with temp_project(github_steps("run: docker run -e RUFF_OUTPUT_FORMAT=github img ruff check .")) as root:
            facts = make_context(root).facts
        [command] = [command for command in facts.of(Command) if command.argv[:1] == ("ruff",)]
        self.assertEqual(command.env.get("RUFF_OUTPUT_FORMAT"), "github")
        self.assertEqual(command.env.get(CONTAINER), "docker")

    def test_an_image_named_by_an_expression_split_at_its_spaces_is_one_image(self) -> None:
        """`docker run ${{ secrets.USER }}/sqlfluff:test lint ...`, the expression split into words."""
        argv = ("docker", "run", "--env=CI=1", "${{", "secrets.USER", "}}/sqlfluff:test", "sqlfluff", "lint", ".")
        command = Command(origin=Origin(path="ci.yml"), job="job", argv=argv, line=" ".join(argv))
        with temp_project({}) as root:
            expanded = DOCKER_RUN.expand(command, make_context(root))
        launched = Launched(argv=("sqlfluff", "lint", "."), env={"CI": "1", CONTAINER: "docker"})
        self.assertEqual(list(expanded or ()), [launched])

    def test_a_container_started_without_a_command_runs_nothing_more(self) -> None:
        for line in (
            "run: docker run -d -p 5432:5432 postgres:16",
            "run: docker run --rm hello-world",
            # Options of the image's own program (its entrypoint), not a command of their own.
            'run: docker run -it "bash:5" --version',
            "run: docker run --rm multiarch/qemu-user-static --reset -p yes",
            "run: docker run --rm --entrypoint=bash",  # no image: docker refuses it
        ):
            with self.subTest(line=line):
                self.assertEqual([argv for argv in _commands(line) if argv[0] != "docker"], [])
                self.assertEqual(_unknowns(line), [])

    def test_an_image_s_own_command_on_the_project_is_outside_code(self) -> None:
        """pillow's: the image's own command, on the checkout mounted, is outside code (docs/rules.md section 1)."""
        for line in (
            "run: docker run -v $GITHUB_WORKSPACE:/Pillow pythonpillow/alpine:main",
            'run: docker run --mount "type=bind,source=$PWD,target=/src" img',
        ):
            with self.subTest(line=line):
                [unknown] = _unknowns(line)
                self.assertIn("own command on the project", unknown.reason)


# ecto's: the integration tests run in a target, which builds another (upstream #264).
EARTHFILE = (
    "VERSION 0.8\nFROM elixir:1.17\n\nintegration-test:\n    BUILD +deps\n"
    "    RUN --privileged mix test && \\\n        mix test.all\n"
    '    RUN ["mix", "credo"]\n\ndeps:\n    RUN mix deps.get\n'
)


class EarthlyTests(unittest.TestCase):
    def test_an_earthly_target_runs_what_its_earthfile_says(self) -> None:
        """`earthly +integration-test` runs its RUN lines (shell form, multi-line, or exec form) and the targets it
        BUILDs."""
        with temp_project({"Earthfile": EARTHFILE, **github_steps("run: earthly -P --ci +integration-test")}) as root:
            facts = make_context(root).facts
        found = [command.argv for command in facts.of(Command) if command.via]
        self.assertEqual(
            found,
            [("earthly", "+deps"), ("mix", "deps.get"), ("mix", "test"), ("mix", "test.all"), ("mix", "credo")],
        )

    def test_a_target_that_is_not_read_is_unknown(self) -> None:
        for files, line, reason in (
            ({}, "run: earthly +test", "there is no Earthfile"),
            ({"Earthfile": "build:\n  RUN make\n"}, "run: earthly +test", "the Earthfile defines no target test"),
            (
                {"Earthfile": "build:\n  RUN make\n"},
                "run: earthly github.com/x/y+test",
                "Earthfiles of other repositories are not read",
            ),
        ):
            with self.subTest(line=line, files=files):
                [unknown] = _unknowns(line, files=files)
                self.assertEqual(
                    (unknown.subject.split(" ")[:3], unknown.reason), (["the", "Earthly", "target"], reason)
                )
