"""Starting a built-in ecosystem with the scaffold."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from emptyproof import scaffold as scaffold_module
from emptyproof.ecosystems import Ecosystem
from emptyproof.scaffold import main, scaffold
from tests.support import uses

ROOT = Path(__file__).parent.parent


class ScaffoldTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / "tests/fixtures/well_configured_go", self.root / "tests/fixtures/well_configured_go")

    def test_writes_what_the_contract_asks_for(self) -> None:
        written = {
            path.relative_to(self.root).as_posix() for path in scaffold(self.root, "nim", "Nim", [".nim", ".nims"])
        }
        self.assertLessEqual(
            {
                "emptyproof/ecosystems/nim/__init__.py",
                "emptyproof/ecosystems/nim/tools.py",
                "emptyproof/ecosystems/nim/practices.py",
                "tests/layouts/nim.py",
                "docs/ecosystems/nim.md",
                "tests/fixtures/bare_nim/src/main.nim",
                "tests/fixtures/well_configured_nim/LICENSE",
                "tests/fixtures/well_configured_nim/.github/workflows/ci-lint.yml",
            },
            written,
        )
        spec = importlib.util.spec_from_file_location(
            "scaffolded_nim", self.root / "emptyproof/ecosystems/nim/__init__.py"
        )
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]  # asserted not None above
        spec.loader.exec_module(module)  # type: ignore[union-attr]  # a spec from a file has a loader
        self.assertIsInstance(module.NIM, Ecosystem)
        self.assertEqual(module.NIM.source_suffixes, {".nim": "Nim", ".nims": "Nim"})

    def test_the_toolchain_is_guessed_from_the_module_name(self) -> None:
        """The setup action, version input and container image are guessed from the module name, for review."""
        scaffold(self.root, "nim", "Nim", [".nim"])
        spec = importlib.util.spec_from_file_location(
            "scaffolded_nim_toolchain", self.root / "emptyproof/ecosystems/nim/__init__.py"
        )
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]  # asserted not None above
        spec.loader.exec_module(module)  # type: ignore[union-attr]  # a spec from a file has a loader
        self.assertTrue(uses(module.NIM, "uses: jiro4989/setup-nim-action@v2\nwith:\n  nim-version: 2.0.8"))
        [named] = (found for found in module.NIM.toolchain.versions if found.search("nim-version: 2.0.8"))
        self.assertEqual(named.search("nim-version: 2.0.8")[1], "2.0.8")
        self.assertTrue(uses(module.NIM, "image: nim:2.0"))
        self.assertFalse(uses(module.NIM, "echo nim"))
        self.assertTrue((self.root / "docs/ecosystems/nim.md").read_text(encoding="utf-8").startswith("# Nim\n"))

    def test_nothing_is_overwritten_and_names_are_checked(self) -> None:
        scaffold(self.root, "nim", "Nim", [".nim"])
        with self.assertRaises(FileExistsError):
            scaffold(self.root, "nim", "Nim", [".nim"])
        for module, suffixes in (("Nim", [".nim"]), ("nim", ["nim"]), ("nim", [])):
            with self.subTest(module=module, suffixes=suffixes), self.assertRaises(ValueError):
                scaffold(self.root, module, "Nim", suffixes)

    def test_the_label_and_suffixes_reach_the_files(self) -> None:
        scaffold(self.root, "nim", "Nim", [".nim", ".nims"])
        profile = (self.root / "emptyproof/ecosystems/nim/__init__.py").read_text(encoding="utf-8")
        self.assertTrue(profile.startswith('"""Nim: recognised by its sources (`.nim`, `.nims`), '), profile[:80])
        for written in (
            '    label="Nim",\n',
            '    source_suffixes={".nim": "Nim", ".nims": "Nim"},\n',
            "NIM = Ecosystem(",
        ):
            with self.subTest(written=written):
                self.assertIn(written, profile)
        for fixture in ("bare_nim", "well_configured_nim"):
            with self.subTest(fixture=fixture):
                self.assertEqual((self.root / f"tests/fixtures/{fixture}/src/main.nim").read_text(encoding="utf-8"), "")
        for relative in (
            "emptyproof/ecosystems/nim/__init__.py",
            "emptyproof/ecosystems/nim/tools.py",
            "emptyproof/ecosystems/nim/practices.py",
            "tests/layouts/nim.py",
            "docs/ecosystems/nim.md",
        ):
            with self.subTest(file=relative):
                self.assertIn("Nim", (self.root / relative).read_text(encoding="utf-8"))
        self.assertIn("`.nim`, `.nims`", (self.root / "docs/ecosystems/nim.md").read_text(encoding="utf-8"))
        self.assertIn(".nim", (self.root / "tests/layouts/nim.py").read_text(encoding="utf-8"))

    def test_the_root_defaults_to_the_working_directory(self) -> None:
        out = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(out):
            self.assertEqual(main(["nim", "Nim", ".nim"]), 0)
        self.assertTrue((self.root / "emptyproof/ecosystems/nim/__init__.py").is_file())
        self.assertEqual(
            out.getvalue().splitlines()[-1],
            "next: the toolchain's patterns, the profile's components, the fixtures' sources and CI, the page's "
            "sections, then the snapshots",
        )

    def test_the_help_describes_the_command(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            main(["--help"])
        text = " ".join(out.getvalue().split())
        self.assertTrue(text.startswith("usage: python -m emptyproof.scaffold"))
        first = " ".join(str(scaffold_module.__doc__).split("\n")[0].split())
        self.assertIn(f"{first} positional arguments:", text)
        for words in (
            "the profile's module name, e.g. haskell",
            "the ecosystem's label, e.g. Haskell",
            "its source suffixes, e.g. .hs .lhs",
            "the project checkout (default: here)",
        ):
            self.assertRegex(text, rf"\s{re.escape(words)}(\s|$)")

    def test_the_command_line(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["nim", "Nim", ".nim", "--root", str(self.root)]), 0)
            self.assertEqual(main(["nim", "Nim", ".nim", "--root", str(self.root)]), 2)
        self.assertIn("tests/layouts/nim.py", out.getvalue())
        self.assertIn("already there", err.getvalue())
        profile = (self.root / "emptyproof/ecosystems/nim/__init__.py").read_text(encoding="utf-8")
        self.assertIn('"Nim"', profile)
