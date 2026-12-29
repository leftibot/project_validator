from __future__ import annotations

import shutil
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import PurePosixPath

from emptyproof.c_family.build import BUILD_DIRECTORY
from emptyproof.checks.committed_artifacts import committed_artifacts
from emptyproof.core import Context, Options, Project, Result, Status
from emptyproof.ecosystems import C_FAMILY
from emptyproof.ecosystems.go import BUILD_OUTPUTS
from emptyproof.ecosystems.python import BYTECODE
from emptyproof.ecosystems.rust import TARGET_DIRECTORY
from emptyproof.policy.outputs import COMMITTED_HINT as HINT
from emptyproof.policy.outputs import judge_committed
from emptyproof.questions.outputs import committed_outputs
from tests.support import FIXTURES, make_context, temp_project
from tests.test_project import git

PASSED = Result.passed("no build outputs are committed")


def _run(files: Mapping[str, str], *, tracked: tuple[str, ...] = (), exclude: str = "") -> Result:
    with temp_project(files) as root:
        if tracked:
            git(root, "init", "-q")
            git(root, "add", *tracked)
        project = Project(root, frozenset({PurePosixPath(exclude)} if exclude else ()))
        return committed_artifacts.run(Context(project, make_context(root).providers, Options()))


class ArtifactTests(unittest.TestCase):
    def test_file_globs_match_a_file_name_at_any_depth(self) -> None:
        self.assertEqual(BUILD_DIRECTORY.artifact("src/deep/main.o"), "src/deep/main.o")
        self.assertEqual(BUILD_DIRECTORY.artifact("lib/libz.so.1"), "lib/libz.so.1")
        self.assertIsNone(BUILD_DIRECTORY.artifact("src/main.cpp"))
        self.assertIsNone(BUILD_DIRECTORY.artifact("docs/o.md"))

    def test_directory_globs_name_the_directory(self) -> None:
        self.assertEqual(BYTECODE.artifact("pkg/__pycache__/m.cpython-314.pyc"), "pkg/__pycache__/")
        self.assertEqual(BYTECODE.artifact("src/demo.egg-info/PKG-INFO"), "src/demo.egg-info/")
        self.assertEqual(BUILD_DIRECTORY.artifact("cmake-build-debug/x/CMakeCache.txt"), "cmake-build-debug/")

    def test_rooted_directory_globs_match_only_at_the_top(self) -> None:
        self.assertEqual(TARGET_DIRECTORY.artifact("target/debug/app"), "target/")
        self.assertIsNone(TARGET_DIRECTORY.artifact("src/target/mod.rs"))
        self.assertIsNone(TARGET_DIRECTORY.artifact("target"))
        self.assertEqual(BUILD_OUTPUTS.artifact("bin/app"), "bin/")
        self.assertIsNone(BUILD_OUTPUTS.artifact("tools/bin/run.sh"))

    def test_a_directory_glob_does_not_match_a_file_of_that_name(self) -> None:
        self.assertIsNone(BYTECODE.artifact("__pycache__"))


class CommittedArtifactsTests(unittest.TestCase):
    def test_declares_the_languages_it_judges(self) -> None:
        self.assertLessEqual(C_FAMILY | {"Python", "Rust", "Go"}, committed_artifacts.languages)

    def test_passes_with_the_well_configured_fixtures(self) -> None:
        for fixture in (
            "well_configured_cpp",
            "well_configured_python",
            "well_configured_rust",
            "well_configured_go",
        ):
            with self.subTest(fixture=fixture):
                self.assertEqual(committed_artifacts.run(make_context(FIXTURES / fixture)), PASSED)

    def test_fails_with_the_bare_fixtures(self) -> None:
        for fixture in ("bare_cpp", "bare_python", "bare_rust", "bare_go"):
            with self.subTest(fixture=fixture):
                self.assertEqual(committed_artifacts.run(make_context(FIXTURES / fixture)).status, Status.FAIL)

    def test_outside_a_checkout_every_file_counts_as_committed_build_trees_too(self) -> None:
        """Outside a git checkout (a tarball, mutmut's copy) every file counts as committed, build trees too."""
        with temp_project({"Cargo.toml": "", "src/main.rs": "", "target/debug/bare": ""}) as root:
            self.assertEqual(committed_artifacts.run(make_context(root)).status, Status.FAIL)

    def test_fails_listing_each_output_once(self) -> None:
        files = {"CMakeLists.txt": "", "main.cpp": "", "build/a.o": "", "build/b.o": "", "src/x.obj": ""}
        expected = Result.failed("2 build outputs are committed", "build/", "src/x.obj", HINT)
        self.assertEqual(_run(files), replace(expected, floor=2 / 5))  # 3 of the 5 files are outputs (#933)

    def test_one_output(self) -> None:
        result = _run({"go.mod": "", "main.go": "", "app.test": ""})
        self.assertEqual(
            (result.status, result.message, result.details),
            (Status.FAIL, "1 build output is committed", ("app.test", HINT)),
        )

    def test_lists_at_most_five(self) -> None:
        files = {"CMakeLists.txt": "", **{f"o{index}.o": "" for index in range(7)}}
        result = _run(files)
        # An empty CMakeLists.txt declares CMake's default languages, C and C++, so the result names them (#738).
        self.assertEqual(result.message, "C and C++: 7 build outputs are committed")
        listed = (*(f"o{index}.o" for index in range(5)), "and 2 more", HINT)
        self.assertEqual(result.details, tuple(f"C and C++: {detail}" for detail in listed))

    def test_lists_five_with_nothing_more(self) -> None:
        files = {"CMakeLists.txt": "", **{f"o{index}.o": "" for index in range(5)}}
        listed = (*(f"o{index}.o" for index in range(5)), HINT)
        self.assertEqual(_run(files).details, tuple(f"C and C++: {detail}" for detail in listed))

    def test_a_file_named_like_an_output_directory_is_not_in_it(self) -> None:
        """target/ holds target/a but not targets.txt; app.test is an output, app.test.go is not (#933)."""
        files = {"Cargo.toml": "", "src/main.rs": "", "target/a": "", "targets.txt": ""}
        self.assertEqual(_run(files, tracked=tuple(files)).floor, 3 / 4)
        self.assertEqual(_run({"go.mod": "", "app.test": "", "app.test.go": ""}).floor, 2 / 3)

    def test_the_answer_counts_the_tracked_files_and_those_in_outputs(self) -> None:
        with temp_project({"go.mod": "", "main.go": "", "app.test": ""}) as root:
            facts = make_context(root).facts
        [found] = committed_outputs("Go", facts).units
        self.assertEqual(
            found.as_dict(),
            {"language": "Go", "unit": ".", "answer": "no", "committed": ["app.test"], "tracked": 3, "inside": 1},
        )
        self.assertEqual(committed_outputs("Go", facts).language, "Go")
        [none] = committed_outputs("Data", facts).units
        self.assertEqual(judge_committed(none, allow_unknown=False), Result.skipped("no known build output of Data"))
        self.assertEqual(
            none.as_dict(),
            {"language": "Data", "unit": ".", "answer": "impossible", "committed": [], "tracked": 0, "inside": 0},
        )
        with temp_project({"go.mod": "", "main.go": ""}) as root:
            [clean] = committed_outputs("Go", make_context(root).facts).units
        self.assertEqual(clean.as_dict()["answer"], "yes")

    def test_labels_each_ecosystem(self) -> None:
        result = _run({"pyproject.toml": "", "dist/x.whl": "", "Cargo.toml": "", "src/main.rs": ""})
        self.assertEqual(result.status, Status.FAIL)
        self.assertEqual(result.message, "Python: 1 build output is committed; Rust: no build outputs are committed")

    def test_honours_excludes(self) -> None:
        result = _run({"CMakeLists.txt": "", "tests/fixtures/a.o": ""}, exclude="tests/fixtures")
        self.assertEqual((result.status, result.message), (Status.PASS, f"C and C++: {PASSED.message}"))

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_only_tracked_files_are_judged_in_a_git_checkout(self) -> None:
        files = {"Cargo.toml": "", "src/main.rs": "", "target/debug/app": "", "local.o": ""}
        self.assertEqual(_run(files, tracked=("Cargo.toml", "src")), PASSED)
        expected = replace(Result.failed("1 build output is committed", "target/", HINT), floor=2 / 3)
        self.assertEqual(_run(files, tracked=("Cargo.toml", "src", "target")), expected)  # local.o is untracked


class BinaryOutputTests(unittest.TestCase):
    def test_a_file_named_like_a_binary_is_one_only_when_it_holds_binary_data(self) -> None:
        sources = {"CMakeLists.txt": "project(x)\n", "a.cpp": ""}
        binary = _run({**sources, "tool.exe": "MZ\0\0"})
        self.assertEqual(binary.status, Status.FAIL)
        self.assertIn("tool.exe", binary.details)
        self.assertEqual(_run({**sources, "tool.exe": "#!/bin/sh\nexec x\n"}), PASSED)


class PlaceholderTests(unittest.TestCase):
    def test_a_directory_holding_only_placeholders_is_no_committed_output(self) -> None:
        """A placeholder like out/coverage/.keep is no committed output (#235); a real output beside it is."""
        sources = {"CMakeLists.txt": "project(x)\n", "a.cpp": ""}
        for placeholder in ("out/coverage/.keep", "build/.gitkeep", "out/.gitignore"):
            with self.subTest(placeholder=placeholder):
                self.assertEqual(_run({**sources, placeholder: ""}), PASSED)
        result = _run({**sources, "out/.gitkeep": "", "out/app.o": "\0"})
        self.assertEqual(result.status, Status.FAIL)

    def test_what_a_build_writes_beside_sources_of_other_languages_is_still_an_output(self) -> None:
        """Sources of another language in dist/ or bin/ do not make the build's outputs there sources (#235)."""
        python = {"pyproject.toml": "[project]\nname = 'p'\n", "p.py": ""}
        go = {"go.mod": "module example.com/x\n", "main.go": "package main\n"}
        cases = {
            "wheel": {**python, "dist/p-1.0-py3-none-any.whl": "PK\0", "dist/release.sh": "#!/bin/sh\n"},
            "binary": {**go, "bin/x": "\x7fELF\0", "bin/x.go": "package main\n"},
            "binary beside a script": {**go, "bin/x": "\x7fELF\0", "bin/run.sh": "#!/bin/sh\n"},
        }
        for name, files in cases.items():
            with self.subTest(name):
                self.assertEqual(_run(files).status, Status.FAIL)

    def test_a_bin_folder_of_shell_scripts_beside_a_go_module_is_no_output(self) -> None:
        """Suffixless scripts are known by their shebang: a shell script is a source, not a build's output."""
        go = {"go.mod": "module example.com/x\n", "main.go": "package main\n"}
        self.assertEqual(_run({**go, "bin/deploy": "#!/bin/sh\necho deploy\n"}).status, Status.PASS)


class SourceTreeTests(unittest.TestCase):
    def test_an_output_folder_inside_a_source_tree_is_the_code_s_own_folder(self) -> None:
        """`src/build/` is a module named build; `app/build/` is no source tree of the same name, but an output (#861:
        not the roles' source roots)."""
        site = {"docusaurus.config.js": "module.exports = {};\n", "package.json": "{}\n"}
        for top, status in (
            ("src", Status.PASS),
            ("lib", Status.PASS),
            *((top, Status.FAIL) for top in ("app", "pkg", "include", "internal", "main")),
        ):
            with self.subTest(top=top):
                self.assertEqual(_run({**site, f"{top}/build/index.html": "<html></html>\n"}).status, status)


class OwnerUnitTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_an_output_counts_for_a_language_of_the_unit_that_holds_it(self) -> None:
        """A build/ counts only for the language of the unit holding it: a .NET project's is not Docusaurus's (#235)."""
        files = {
            "website/docusaurus.config.js": "module.exports = {};\n",
            "website/docs/intro.md": "# Intro\n",
            "website/package.json": '{"dependencies": {"@docusaurus/core": "3.0.0"}}\n',
            "src/Foo.Analyzers/Foo.Analyzers.csproj": "<Project Sdk='Microsoft.NET.Sdk'></Project>\n",
            "src/Foo.Analyzers/A.cs": "class A {}\n",
            "src/Foo.Analyzers/build/Foo.targets": "<Project></Project>\n",
        }
        result = _run(files)
        self.assertNotIn("src/Foo.Analyzers/build/", " ".join((result.message, *result.details)), result)
        # A language's output counts wherever it is: node_modules/ at a Perl root, for a vendored tool's JavaScript.
        perl = {"Makefile.PL": "", "lib/A.pm": "", "tools/js/package.json": "{}\n", "tools/js/a.js": ""}
        vendored = {**perl, "node_modules/x/index.js": "", "node_modules/x/package.json": "{}\n"}
        committed = _run(vendored, tracked=tuple(vendored))
        self.assertIn("JavaScript: node_modules/", committed.details, committed)
        site = {"docusaurus.config.js": "module.exports = {};\n", "package.json": "{}\n"}
        built = _run({**files, **site, "build/index.html": "<html></html>\n"})
        self.assertIn("Documentation site: build/", built.details, built)
