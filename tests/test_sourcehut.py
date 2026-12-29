"""sourcehut builds: `.build.yml` and `.builds/*.yml` are each a job with an image, packages and tasks (#472)."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.checks.ci_present import ci_present
from emptyproof.core import Status
from emptyproof.facts import CiJob, Command, Facts, PartlyRead, Unknown
from emptyproof.facts.expansion import OUTSIDE
from tests.support import argvs, make_context, temp_project

# sway's .builds/alpine.yml, cut down: it clones wlroots beside sway and builds both; each task starts in home.
SWAY_ALPINE = """\
image: alpine/edge
packages:
  - meson
  - scdoc
  - wayland-dev
sources:
  - https://github.com/swaywm/sway
  - https://gitlab.freedesktop.org/wlroots/wlroots.git
tasks:
  - wlroots: |
      cd wlroots
      meson setup --prefix=/usr build -Dexamples=false
      ninja -C build
  - setup: |
      cd sway
      meson setup build --fatal-meson-warnings -Dauto_features=enabled -Dtray=disabled
  - build: |
      cd sway
      ninja -C build
"""
# sway's .builds/freebsd.yml, cut the same way.
SWAY_FREEBSD = """\
image: freebsd/latest
packages:
- devel/meson
sources:
- https://github.com/swaywm/sway
- https://gitlab.freedesktop.org/wlroots/wlroots.git
tasks:
- build: |
    cd sway
    ninja -C build
"""
ORIGIN = '[remote "origin"]\n\turl = https://github.com/swaywm/sway.git\n'


def _facts(files: Mapping[str, str]) -> Facts:
    with temp_project({"meson.build": "project('sway', 'c')\n", "main.c": "int main(void) {}\n", **files}) as root:
        return make_context(root).facts


def _commands(facts: Facts) -> list[tuple[str, tuple[str, ...], str | None]]:
    return [(command.job, command.argv, command.directory) for command in facts.of(Command)]


class SourcehutTests(unittest.TestCase):
    def test_each_manifest_is_a_job_on_its_image(self) -> None:
        facts = _facts({".builds/alpine.yml": SWAY_ALPINE, ".builds/freebsd.yml": SWAY_FREEBSD, ".git/config": ORIGIN})
        self.assertEqual(
            [(job.id, job.provider, job.name, job.os, job.image) for job in facts.of(CiJob)],
            [
                (".builds/alpine.yml", "sourcehut builds", "alpine", "linux", "alpine/edge"),
                (".builds/freebsd.yml", "sourcehut builds", "freebsd", "freebsd", "freebsd/latest"),
            ],
        )
        self.assertEqual(list(facts.of(Unknown)), [])

    def test_the_tasks_run_in_the_project_once_they_enter_its_source(self) -> None:
        """Tasks start in home; the project is the origin's source, so `cd sway` enters it and `cd wlroots` does not."""
        facts = _facts({".builds/alpine.yml": SWAY_ALPINE, ".git/config": ORIGIN})
        job = ".builds/alpine.yml"
        self.assertEqual(
            _commands(facts),
            [
                (job, ("apk", "add", "meson", "scdoc", "wayland-dev"), OUTSIDE),
                (job, ("cd", "wlroots"), "../wlroots"),
                (job, ("meson", "setup", "--prefix=/usr", "build", "-Dexamples=false"), "../wlroots"),
                (job, ("ninja", "-C", "build"), "../wlroots"),
                (job, ("cd", "sway"), "."),
                (
                    job,
                    ("meson", "setup", "build", "--fatal-meson-warnings", "-Dauto_features=enabled", "-Dtray=disabled"),
                    ".",
                ),
                (job, ("cd", "sway"), "."),
                (job, ("ninja", "-C", "build"), "."),
            ],
        )

    def test_a_task_fails_the_build_at_its_first_failing_command(self) -> None:
        """Tasks run under `set -xe`, without pipefail."""
        manifest = "image: debian/stable\ntasks:\n  - test: |\n      make check | tee log\n      make lint || true\n"
        facts = _facts({".build.yml": manifest})
        self.assertEqual(
            [(command.argv, command.advisory) for command in facts.of(Command)],
            [
                (("make", "check"), "piped into tee without pipefail"),
                (("tee", "log"), ""),
                (("make", "lint"), "|| true"),
                (("true",), ""),
            ],
        )

    def test_a_lone_source_is_the_project_and_the_environment_is_the_jobs(self) -> None:
        """With no origin, `cd ./<project>` still enters the project (home-manager)."""
        manifest = (
            "image: nixos/unstable\nsources:\n  - https://git.sr.ht/~rycee/home-manager\n"
            'environment:\n  NIX_CONFIG: "experimental-features = nix-command flakes"\n'
            "packages:\n  - nixos.jq\ntasks:\n  - build: |\n      cd ./home-manager\n      nix build -L .#docs-html\n"
        )
        facts = _facts({".builds/manual.yml": manifest})
        (job,) = facts.of(CiJob)
        self.assertEqual(
            (job.name, job.os, job.env),
            ("manual", "linux", {"NIX_CONFIG": "experimental-features = nix-command flakes"}),
        )
        self.assertEqual(
            _commands(facts)[1:],
            [
                (".builds/manual.yml", ("cd", "./home-manager"), "."),
                (".builds/manual.yml", ("nix", "build", "-L", ".#docs-html"), "."),
            ],
        )
        self.assertEqual(next(iter(facts.of(Command))).env["NIX_CONFIG"], "experimental-features = nix-command flakes")

    def test_a_build_yml_at_the_root_is_a_job_too(self) -> None:
        facts = _facts({".build.yml": "image: archlinux\ntasks:\n  - test: make check\n"})
        self.assertEqual([(job.id, job.name, job.os) for job in facts.of(CiJob)], [(".build.yml", "build", "linux")])
        self.assertEqual(argvs(facts), [("make", "check")])

    def test_a_task_read_in_part_is_noted_where_it_is_and_what_was_read_still_runs(self) -> None:
        """An unclosed quote is noted at the task's place in `tasks`; the commands read are kept."""
        manifest = 'image: alpine/edge\ntasks:\n  - test: |\n      echo "unterminated\n'
        facts = _facts({".build.yml": manifest})
        self.assertEqual(argvs(facts), [("echo", "unterminated")])
        self.assertEqual([note.origin.at for note in facts.of(PartlyRead)], [("tasks", 0, "test")])

    def test_only_the_tasks_that_name_a_script_run(self) -> None:
        """Only `name: script` entries are tasks; a bare command or a name with no script is skipped."""
        manifest = "image: alpine/edge\ntasks:\n  - make lint\n  - docs:\n  - test: |\n      make check\n"
        self.assertEqual(argvs(_facts({".build.yml": manifest})), [("make", "check")])

    def test_a_manifest_that_is_no_mapping_is_no_job(self) -> None:
        """An empty `.build.yml`, or a top-level list, has nothing to run."""
        for manifest in ("", "- image: alpine/edge\n"):
            with self.subTest(manifest=manifest):
                facts = _facts({".build.yml": manifest})
                self.assertEqual((list(facts.of(CiJob)), argvs(facts)), ([], []))

    def test_sourcehut_builds_are_ci(self) -> None:
        """A project with only .builds/ has CI (sway)."""
        files = {".builds/alpine.yml": SWAY_ALPINE, ".git/config": ORIGIN, "meson.build": "project('sway', 'c')\n"}
        with temp_project(files) as root:
            result = ci_present.run(make_context(root))
        self.assertEqual(result.status, Status.PASS)
        self.assertIn("sourcehut builds", result.message)


if __name__ == "__main__":
    unittest.main()
