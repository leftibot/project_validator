"""File soundness (upstream #383, part B): CI checks binary and asset files with ClamAV, YARA or a decoder."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.checks.file_soundness import file_soundness
from project_validator.core import Options, Result, Status
from tests.support import github_job, make_context, temp_project


def _run(files: Mapping[str, str], *steps: str) -> Result:
    with temp_project({**files, **(github_job("ubuntu-latest", *steps) if steps else {})}) as root:
        return file_soundness.run(make_context(root))


class FileSoundnessTests(unittest.TestCase):
    def test_a_project_without_such_files_skips(self) -> None:
        self.assertEqual(_run({"src/a.py": ""}).status, Status.SKIP)

    def test_a_tool_for_each_kind_passes(self) -> None:
        for files, step, tool in (
            ({"docs/logo.png": ""}, "magick identify -regard-warnings docs/logo.png", "ImageMagick"),
            ({"docs/logo.png": ""}, "pngcheck docs/*.png", "pngcheck"),
            ({"docs/guide.pdf": ""}, "qpdf --check docs/guide.pdf", "qpdf"),
            ({"fonts/a.ttf": ""}, "fontbakery check-universal fonts/a.ttf", "fontbakery"),
            ({"media/a.mp3": ""}, "ffprobe -v error media/a.mp3", "ffprobe"),
            ({"models/a.glb": ""}, "gltf_validator models/a.glb", "glTF Validator"),
            ({"docs/logo.png": "", "dist/a.zip": ""}, "clamscan -r .", "ClamAV"),
        ):
            with self.subTest(step=step):
                self.assertEqual(_run(files, step), Result.passed(f"CI checks the binary files with {tool}"))

    def test_a_kind_no_tool_checks_fails_naming_it(self) -> None:
        result = _run({"docs/logo.png": "", "docs/guide.pdf": ""}, "pngcheck docs/*.png")
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "no tool checks the PDF document files (docs/guide.pdf)")
        self.assertEqual(_run({"docs/LOGO.PNG": ""}).message, "no tool checks the image files (docs/LOGO.PNG)")
        many = {f"docs/{name}.png": "" for name in "abcde"}
        self.assertEqual(
            _run({**many, "a.ttf": ""}).message,
            "no tool checks the image files (docs/a.png, docs/b.png, docs/c.png and 2 more); "
            "no tool checks the font files (a.ttf)",
        )

    def test_vendored_files_are_not_the_projects(self) -> None:
        self.assertEqual(_run({"third_party/x/logo.png": ""}).status, Status.SKIP)

    def test_a_tool_is_claimed_by_its_command_not_its_name(self) -> None:
        for step in ("echo pngcheck", "identify docs/logo.png", "qpdf --show-npages docs/logo.png"):
            with self.subTest(step=step):
                self.assertEqual(_run({"docs/logo.png": ""}, step).status, Status.FAIL)

    def test_a_pre_commit_hook_counts(self) -> None:
        hooks = (
            "repos:\n  - repo: local\n    hooks:\n      - id: png\n        entry: pngcheck\n        language: system\n"
        )
        result = _run({"docs/logo.png": "", ".pre-commit-config.yaml": hooks}, "pre-commit run --all-files")
        self.assertEqual(result, Result.passed("CI checks the binary files with pngcheck"))
        # Where CI does not run it, it runs only on developers' machines (#809).
        result = _run({"docs/logo.png": "", ".pre-commit-config.yaml": hooks}, "pytest")
        self.assertEqual(result.status, Status.FAIL)

    def test_a_run_that_cannot_fail_ci_is_named_not_counted(self) -> None:
        result = _run({"docs/logo.png": ""}, "clamscan -r . || true")
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("ClamAV", "\n".join(result.details))

    def test_an_unread_command_makes_it_unknown_unless_allowed(self) -> None:
        files = {"docs/logo.png": "", **github_job("ubuntu-latest", "make check"), "Makefile": "check:\n\t$(CHECK) .\n"}
        with temp_project(files) as root:
            self.assertEqual(file_soundness.run(make_context(root)).status, Status.UNKNOWN)
            allowed = file_soundness.run(make_context(root, Options(allow_unknown=True)))
        self.assertEqual(allowed.message, "no tool checks the image files (docs/logo.png)")
