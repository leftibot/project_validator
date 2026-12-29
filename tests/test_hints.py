"""Next-step hints (upstream #484): every next step says what to do, naming the project's own files, build systems
and tools, or a placeholder (`<your .asd file>`), never an invented name."""

from __future__ import annotations

import unittest
from collections.abc import Mapping

from emptyproof.analysis import analyse
from emptyproof.hints import ADVICE, hint
from emptyproof.plugins import discover
from tests.support import FIXTURES, make_context, temp_project

WORKFLOW = """\
    on: push
    jobs:
      build:
        runs-on: ubuntu-latest
        steps:
          - uses: actions/checkout@v4
          - run: make
"""


def hints_of(files: Mapping[str, str]) -> dict[tuple[str, str], str]:
    """(check, ecosystem) -> the hint of each next step of a project holding `files`."""
    with temp_project(files) as root:
        found = analyse(make_context(root), discover().checks).score
    if found is None:
        raise AssertionError("not scored")
    return {(step.check, step.ecosystem): step.hint for step in found.next_steps}


def all_hints(files: Mapping[str, str]) -> str:
    return "\n".join(hints_of(files).values())


class EveryNextStepHasAHintTests(unittest.TestCase):
    def test_every_next_step_of_every_fixture_says_what_to_do(self) -> None:
        # Every (check, ecosystem) next step the fixtures produce; the bare ones fail nearly everything.
        fixtures = sorted(path for path in FIXTURES.iterdir() if path.is_dir())
        for fixture in fixtures:
            found = analyse(make_context(fixture), discover().checks).score
            for step in found.next_steps if found is not None else ():
                with self.subTest(fixture=fixture.name, check=step.check, ecosystem=step.ecosystem):
                    self.assertTrue(step.hint, f"no hint for: {step.message}")

    def test_a_detail_for_one_language_of_several_says_what_to_do(self) -> None:
        # fredwu/crawler: "Elixir: consider a CI job that runs mix format --check-formatted".
        detail = "Elixir: consider a CI job that runs mix format --check-formatted"
        self.assertEqual(hint(("Elixir: CI never runs mix format", detail)), detail)
        self.assertEqual(
            hint(("GitHub Actions: run actionlint (rhysd/actionlint) in CI",)).split(":")[0], "GitHub Actions"
        )

    def test_a_setting_written_as_code_says_what_to_do(self) -> None:
        self.assertEqual(hint(("set(CMAKE_EXPORT_COMPILE_COMMANDS ON)",)), "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)")

    def test_what_was_found_is_no_hint(self) -> None:
        self.assertEqual(hint(("not read: the action x/y@v1", "dist/", "YAML: config.yaml:2:1: expected ','")), "")
        self.assertIn("consider", ADVICE)

    def test_no_ci_says_to_add_it(self) -> None:
        # A project with no CI (springsecuritytotp) got no hint for ci-present or platform-matrix.
        found = hints_of({"server/pom.xml": "<project/>", "server/src/main/java/App.java": "class App {}\n"})
        self.assertTrue(found[("ci-present", "")].startswith("add a CI configuration"))
        self.assertIn("CI", found[("platform-matrix", "JVM")])

    def test_no_tests_says_which_to_add(self) -> None:
        # "no tests found (…)" had no hint (pybind11's shell scripts, sinatra).
        found = hints_of({"run.sh": "#!/bin/sh\necho hi\n", ".github/workflows/ci.yml": WORKFLOW})
        self.assertTrue(found[("tests-run", "Shell")].startswith("add tests"))

    def test_no_lints_says_to_enable_them(self) -> None:
        # "no Aqua.jl checks found" had no hint (Distances.jl).
        found = hints_of({"Project.toml": 'name = "Distances"\n', "src/Distances.jl": "module Distances\nend\n"})
        self.assertIn("Aqua", found[("compiler-warnings", "Julia")])

    def test_no_coverage_says_what_measures_it(self) -> None:
        # "no branch coverage measurement found" had no hint (sinatra).
        found = hints_of({"lib/app.rb": "puts 1\n", "Gemfile": "source 'https://rubygems.org'\n"})
        self.assertTrue(found[("coverage", "Ruby")].startswith("consider measuring branch coverage in CI"))


class NamesFromTheProjectTests(unittest.TestCase):
    def test_sblint_names_the_project_s_system_definition_or_a_placeholder(self) -> None:
        # The sblint hint named shop.asd, which woo lacks.
        lisp = "(defun f () 1)\n"
        woo = all_hints(
            {"woo.asd": "(defsystem woo)\n", "woo-test.asd": "(defsystem woo-test)\n", "src/woo.lisp": lisp}
        )
        self.assertNotIn("shop", woo)
        self.assertIn("sblint <your .asd file>", woo)
        one = all_hints({"woo.asd": "(defsystem woo)\n", "src/woo.lisp": lisp})
        self.assertIn("sblint woo.asd", one)
        self.assertNotIn("shop", one)

    def test_latex_hints_name_the_project_s_document_or_a_placeholder(self) -> None:
        # chktex and latexindent hints named main.tex, which biblatex lacks.
        document = "\\documentclass{article}\n\\begin{document}\n\\input{chapter}\n\\end{document}\n"
        many = all_hints({"doc/biblatex.tex": document, "doc/quickstart.tex": document})
        self.assertNotIn("main.tex", many)
        self.assertIn("chktex -q <your .tex document>", many)
        one = all_hints({"thesis.tex": document, "chapter.tex": "\\section{One}\n"})
        self.assertIn("chktex -q thesis.tex", one)

    def test_zig_hints_name_the_project_s_root_file_or_a_placeholder(self) -> None:
        # The coverage hint named src/main.zig; zigup's sources are at the top.
        files = {
            "build.zig": 'const std = @import("std");\npub fn build(b: *std.Build) void { _ = b; }\n',
            "zigup.zig": 'pub fn main() void {}\ntest "x" {}\n',
            "zip.zig": "pub fn f() void {}\n",
            ".github/workflows/ci.yml": WORKFLOW.replace("make", "zig build test"),
        }
        one = all_hints(files)
        self.assertNotIn("src/main.zig", one)
        self.assertIn("zig test zigup.zig", one)
        two = all_hints({**files, "win32exelink.zig": "pub fn main() void {}\n"})
        self.assertIn("zig test <your root .zig file>", two)

    def test_eldev_projects_are_advised_in_eldev(self) -> None:
        # projectile builds with Eldev, yet the hints said `eask lint`.
        found = all_hints(
            {
                "Eldev": "(eldev-use-package-archive 'gnu)\n",
                "projectile.el": ";;; projectile.el --- x -*- lexical-binding: t -*-\n(defun projectile-x () 1)\n",
                ".github/workflows/ci.yml": WORKFLOW.replace("make", "eldev -p -dtT test"),
            }
        )
        self.assertNotIn("eask", found)
        self.assertIn("eldev lint", found)

    def test_an_alternative_for_a_build_system_the_project_lacks_is_left_out(self) -> None:
        cmake = "cmake_minimum_required(VERSION 3.20)\nproject(x C)\nadd_executable(x main.c)\n"
        found = hints_of({"CMakeLists.txt": cmake, "main.c": "int main(void) { return 0; }\n"})
        extensions = found[("compiler-extensions", "C")]
        self.assertIn("CMAKE_C_EXTENSIONS", extensions)
        self.assertNotIn("Meson", extensions)
        # Stockfish builds with a Makefile, yet was told to set(CMAKE_CXX_EXTENSIONS OFF).
        make = hints_of({"src/Makefile": "all:\n\t$(CXX) -c main.cpp\n", "src/main.cpp": "int main() { return 0; }\n"})
        self.assertEqual(make[("compiler-extensions", "C++")], "compile with -std=c++20, not its GNU dialect")
        self.assertNotIn("CMAKE", make[("warnings-as-errors", "C++")])


class IgnoredOutputsTests(unittest.TestCase):
    def test_the_rocks_tree_is_asked_for_only_with_luarocks(self) -> None:
        # A Neovim plugin with no rockspec (Comment.nvim) was asked to ignore lua_modules and .luarocks.
        plugin = {"lua/Comment/init.lua": "local M = {}\nreturn M\n", ".gitignore": "doc/tags\n"}
        self.assertNotIn("lua_modules", all_hints(plugin))
        rock = {**plugin, "comment-scm-1.rockspec": 'package = "comment"\nversion = "scm-1"\n'}
        self.assertIn("lua_modules", all_hints(rock))


if __name__ == "__main__":
    unittest.main()
